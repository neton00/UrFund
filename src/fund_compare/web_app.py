"""Local UrFund app with member authentication and searchable fund catalog."""

import hashlib
import hmac
import logging
import os
import re
import secrets
from dataclasses import asdict
from datetime import timedelta, timezone
from functools import wraps
from pathlib import Path
from threading import Lock
from time import perf_counter, time
from zoneinfo import ZoneInfo

import click
from flask import Flask, abort, current_app, flash, g, jsonify, redirect, render_template, request, session, url_for
from flask_wtf.csrf import CSRFError, CSRFProtect, generate_csrf
from itsdangerous import BadData, URLSafeTimedSerializer
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from .admin_passkeys import register_admin_passkeys
from .catalog_db import FUND_TYPES, catalog_search_condition, open_catalog, products
from .common import read_config
from .conversation import MAX_MESSAGE_LENGTH, Conversation, conversation_turn
from .member_db import MemberStore, session_digest
from .security import (
    MIN_PASSWORD_LENGTH, hash_password, load_password_blocklist, needs_password_rehash,
    password_error, verify_password,
)


UNKNOWN_PASSWORD_HASH = hash_password(secrets.token_hex(24))
USERNAME_PATTERN = re.compile(r"[a-z0-9_.-]{3,32}")
RISK_OPTIONS = {
    1: "매우 높은 위험", 2: "높은 위험", 3: "다소 높은 위험",
    4: "보통 위험", 5: "낮은 위험", 6: "매우 낮은 위험",
}
FUND_FIELDS = (
    products.c.product_id, products.c.product_name, products.c.product_type, products.c.risk_grade,
    products.c.risk_grade_label, products.c.maturity_type, products.c.protected_type, products.c.source_dataset_id,
)


def validated_account(username, display_name, password, blocklist):
    if not USERNAME_PATTERN.fullmatch(username):
        return "아이디는 영문 소문자·숫자·밑줄·점·하이픈으로 3~32자 입력해 주세요."
    if not 1 <= len(display_name) <= 40:
        return "표시 이름을 1~40자로 입력해 주세요."
    return password_error(password, username, blocklist)


def login_required(view):
    @wraps(view)
    def guarded(*args, **kwargs):
        if g.member is None:
            if api_request():
                return jsonify(error="로그인이 필요합니다."), 401
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return guarded


def admin_required(view):
    @login_required
    @wraps(view)
    def guarded(*args, **kwargs):
        if g.member["role"] != "admin":
            abort(403)
        if current_app.config["ADMIN_PASSKEY_ORIGIN"] and g.member["passkey_verified_until"] <= int(time()):
            if api_request():
                return jsonify(error="웹 회원 관리 화면에서 관리자 패스키 인증을 완료해 주세요."), 403
            return redirect(url_for("admin_passkeys.checkpoint"))
        return view(*args, **kwargs)
    return guarded


def api_request():
    return request.path.startswith("/api/")


def field(name):
    payload = request.get_json(silent=True) if api_request() else request.form
    value = payload.get(name) if hasattr(payload, "get") else None
    return value if isinstance(value, str) else ""


def member_payload(member):
    if member is None:
        return None
    return {
        **{key: member[key] for key in ("id", "username", "display_name", "role")},
        "created_at": member["created_at"].isoformat(sep=" ", timespec="seconds"),
        "active": bool(member["active"]),
    }


def outcome(message, destination, status=200):
    if api_request():
        return jsonify({"error" if status >= 400 else "message": message}), status
    flash(message, "error" if status >= 400 else "success")
    if status < 400:
        return redirect(url_for(destination))
    return None


def create_app(test_config=None):
    app = Flask(__name__, instance_path=str(Path("instance").resolve()))
    production = os.getenv("URFUND_ENV") == "production"
    secret = os.getenv("URFUND_SECRET_KEY")
    app.config.from_mapping(
        SECRET_KEY=secret or secrets.token_hex(32),
        MEMBERS_DB=Path(os.getenv("URFUND_MEMBERS_DB") or Path(app.instance_path) / "members.sqlite3"),
        MEMBERS_URL=os.getenv("URFUND_MEMBERS_URL"),
        CATALOG_DB=Path(os.getenv("URFUND_LOCAL_CATALOG") or Path(app.instance_path) / "catalog.sqlite3"),
        DB_TLS_CA=os.getenv("URFUND_DB_TLS_CA"),
        ADMIN_PASSKEY_ORIGIN=os.getenv("URFUND_ADMIN_PASSKEY_ORIGIN"),
        PASSWORD_BLOCKLIST_PATH=os.getenv("URFUND_PASSWORD_BLOCKLIST"),
        SESSION_COOKIE_NAME="__Host-urfund" if production else "session",
        SESSION_COOKIE_PATH="/",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.getenv("URFUND_HTTPS") == "1",
        MAX_CONTENT_LENGTH=64 * 1024,
        PERMANENT_SESSION_LIFETIME=timedelta(minutes=30),
        SESSION_IDLE_TIMEOUT_SECONDS=15 * 60,
        SESSION_REFRESH_EACH_REQUEST=False,
        OPEN_REGISTRATION=not production,
        AUTH_WINDOW_SECONDS=300,
        LOGIN_ATTEMPTS=12,
        ACCOUNT_LOGIN_ATTEMPTS=8,
        REGISTRATION_ATTEMPTS=6,
        MODEL_CONFIG=Path("configs/experiment.toml"),
        CATALOG_VERSION=os.getenv("URFUND_CATALOG_VERSION"),
        CATALOG_AS_OF=os.getenv("URFUND_CATALOG_AS_OF"),
        MIN_PASSWORD_LENGTH=MIN_PASSWORD_LENGTH,
    )
    if test_config:
        app.config.update(test_config)
    password_blocklist = load_password_blocklist(app.config["PASSWORD_BLOCKLIST_PATH"])
    if production and (not secret or len(secret) < 32 or not app.config["SESSION_COOKIE_SECURE"]):
        raise RuntimeError("Production requires a persistent secret and HTTPS session cookies.")
    if production:
        app.logger.setLevel(logging.INFO)
    member_store = MemberStore(app.config["MEMBERS_DB"], app.config["MEMBERS_URL"],
                               require_tls=production, ca_file=app.config["DB_TLS_CA"])
    if member_store.remote:
        member_store.verify_schema()
    member_columns = member_store.members.c
    catalog = open_catalog(app.config["CATALOG_DB"], require_tls=production, ca_file=app.config["DB_TLS_CA"])
    recommendation_lock = Lock()
    recommender = None
    recommendation_version = "configured"
    CSRFProtect(app)
    conversation_tokens = URLSafeTimedSerializer(app.secret_key, salt=f"urfund-conversation-v1:{member_store.session_scope}")

    def rate_key(kind, identifier):
        key = app.secret_key.encode() if isinstance(app.secret_key, str) else app.secret_key
        return hmac.new(key, f"{kind}:{identifier}".encode(), hashlib.sha256).hexdigest()

    def check_attempt(action, limit, client_key=None):
        seconds = app.config["AUTH_WINDOW_SECONDS"]
        window = int(time()) // seconds
        if client_key is None:
            client_key = rate_key("ip", request.remote_addr or "unknown")
        if member_store.take_attempt(action, client_key, window, limit):
            return None
        message = "요청이 많습니다. 잠시 기다렸다가 다시 시도해 주세요."
        response = jsonify(error=message) if api_request() else render_template("error.html", message=message)
        return response, 429, {"Retry-After": str(seconds - int(time()) % seconds)}

    if app.config["ADMIN_PASSKEY_ORIGIN"]:
        register_admin_passkeys(
            app, member_store, production=production, login_required=login_required,
            rate_limit=lambda: check_attempt("admin_passkey", app.config["ACCOUNT_LOGIN_ATTEMPTS"],
                                             rate_key("account", g.member["username"])),
        )

    def open_member_session(member_id, version):
        handle = member_store.create_session(
            member_id, version, int(time()), int(app.permanent_session_lifetime.total_seconds()),
            app.config["SESSION_IDLE_TIMEOUT_SECONDS"],
        )
        member_store.revoke_session(session.get("auth_session"))
        session.clear()
        session.permanent = True
        session.update(auth_session=handle, member_store=member_store.session_scope)
        g.pop("csrf_token", None)

    def get_recommender():
        nonlocal recommender, recommendation_version
        if recommender is not None:
            return recommender
        factory = app.config.get("RECOMMENDER_FACTORY")
        if factory is not None:
            recommender = factory(catalog)
            return recommender
        from .recommend import RecommendationService

        config = read_config(app.config["MODEL_CONFIG"])
        folder = Path(config["training"]["output"]) / "constrained" / "checkpoint"
        if not (folder / "adapter_model.safetensors").is_file():
            raise FileNotFoundError("Constrained adapter is missing.")
        recommender = RecommendationService(catalog, config["model"], folder, structured=True)
        adapters = [folder]
        if recommender.has_unconstrained_adapter:
            adapters.append(folder.parent.parent / "grounded" / "checkpoint")
        if recommender.has_search_adapter:
            adapters.append(folder.parent.parent / "catalog_search" / "checkpoint")
        digests = []
        for adapter in adapters:
            with (adapter / "adapter_model.safetensors").open("rb") as weights:
                digests.append(hashlib.file_digest(weights, "sha256").hexdigest()[:12])
        revision = config["model"].get("revision", "unpinned")[:12]
        recommendation_version = "/".join([revision, *digests])
        return recommender

    @app.before_request
    def identify_member():
        g.member = None
        if session.get("auth_session") is not None or "member_id" in session:
            if session.get("member_store") == member_store.session_scope:
                g.member = member_store.member_for_session(
                    session.get("auth_session"), int(time()), app.config["SESSION_IDLE_TIMEOUT_SECONDS"],
                )
            if g.member is None:
                session.clear()

    @app.after_request
    def protect_response(response):
        if api_request() or g.get("member") is not None or request.endpoint in ("login", "register"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if production:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    @app.errorhandler(CSRFError)
    def invalid_form(_error):
        if api_request():
            return jsonify(error="요청 토큰이 만료됐어요. 다시 시도해 주세요."), 400
        return render_template("error.html", message="양식이 만료됐어요. 이전 화면을 새로 고친 뒤 다시 시도해 주세요."), 400

    @app.errorhandler(403)
    def forbidden(_error):
        if api_request():
            return jsonify(error="이 화면에 접근할 권한이 없습니다."), 403
        return render_template("error.html", message="이 화면에 접근할 권한이 없습니다."), 403

    @app.get("/api/session")
    def api_session():
        return jsonify(member=member_payload(g.member), csrf_token=generate_csrf(),
                       open_registration=app.config["OPEN_REGISTRATION"])

    @app.template_filter("seoul_date")
    def seoul_date(timestamp):
        utc_date = timestamp.replace(tzinfo=timezone.utc)
        return utc_date.astimezone(ZoneInfo("Asia/Seoul")).date().isoformat()

    @app.get("/")
    def index():
        return redirect(url_for("advisor" if g.member is not None else "login"))

    @app.get("/advisor")
    @login_required
    def advisor():
        return render_template("advisor.html", max_message_length=MAX_MESSAGE_LENGTH)

    @app.post("/api/register")
    @app.route("/register", methods=["GET", "POST"])
    def register():
        if not app.config["OPEN_REGISTRATION"]:
            if api_request():
                return jsonify(error="승인된 계정으로 로그인해 주세요."), 403
            abort(403)
        if g.member is not None:
            if api_request():
                return jsonify(error="이미 로그인 중입니다."), 409
            return redirect(url_for("advisor"))
        if request.method == "POST":
            limited = check_attempt("register", app.config["REGISTRATION_ATTEMPTS"])
            if limited:
                return limited
            username = field("username").strip().lower()
            display_name = field("display_name").strip()
            password = field("password")
            error = validated_account(username, display_name, password, password_blocklist)
            status = 400
            if not error:
                try:
                    member_store.add(username, display_name, hash_password(password))
                except IntegrityError:
                    error = "이미 사용 중인 아이디입니다."
                    status = 409
                else:
                    return outcome("가입이 완료됐어요. 로그인해 주세요.", "login", 201)
            response = outcome(error, "register", status)
            if response:
                return response
        return render_template("auth.html", registering=True)

    @app.post("/api/login")
    @app.route("/login", methods=["GET", "POST"])
    def login():
        if g.member is not None:
            if api_request():
                return jsonify(member=member_payload(g.member), csrf_token=generate_csrf())
            return redirect(url_for("advisor"))
        if request.method == "POST":
            limited = check_attempt("login", app.config["LOGIN_ATTEMPTS"])
            if limited:
                return limited
            username = field("username").strip().lower()
            password = field("password")
            account_key = rate_key("account", username) if USERNAME_PATTERN.fullmatch(username) else None
            if account_key is not None:
                limited = check_attempt("login_account", app.config["ACCOUNT_LOGIN_ATTEMPTS"], account_key)
                if limited:
                    return limited
            member = member_store.find(member_columns.username == username)
            password_hash = UNKNOWN_PASSWORD_HASH if member is None else member["password_hash"]
            if verify_password(password_hash, password) and member and member["active"]:
                if needs_password_rehash(password_hash):
                    member_store.update(member_columns.id == member["id"], member_columns.password_hash == password_hash,
                                        password_hash=hash_password(password))
                open_member_session(member["id"], member["session_version"])
                if account_key is not None:
                    member_store.clear_attempts("login_account", account_key)
                if api_request():
                    return jsonify(member=member_payload(member), csrf_token=generate_csrf())
                return redirect(url_for("advisor"))
            response = outcome("로그인할 수 없습니다. 아이디와 비밀번호를 확인해 주세요.", "login", 401)
            if response:
                return response
        return render_template("auth.html", registering=False)

    @app.post("/api/logout")
    @app.post("/logout")
    def logout():
        member_store.revoke_session(session.get("auth_session"))
        session.clear()
        if api_request():
            if hasattr(g, "csrf_token"):
                del g.csrf_token
            return jsonify(member=None, csrf_token=generate_csrf())
        return redirect(url_for("login"))

    @app.get("/api/funds")
    @app.get("/funds")
    @login_required
    def funds():
        question = request.args.get("q", "").strip()[:200]
        product_type = request.args.get("type", "")
        risk = request.args.get("risk", type=int)
        page = request.args.get("page", type=int, default=1 if "page" not in request.args else None)
        if page is None or not 1 <= page <= 10000 or (product_type and product_type not in FUND_TYPES) or (
            request.args.get("risk") not in (None, "") and risk not in RISK_OPTIONS
        ):
            error = "상품 유형·위험등급·페이지 값을 확인해 주세요."
            if api_request():
                return jsonify(error=error), 400
            return render_template("error.html", message=error), 400
        statement = select(*FUND_FIELDS)
        if question:
            statement = statement.where(catalog_search_condition(question))
        if product_type in FUND_TYPES:
            statement = statement.where(products.c.product_type == product_type)
        if risk in RISK_OPTIONS:
            statement = statement.where(products.c.risk_grade == risk)
        try:
            with catalog.connect() as connection:
                total = connection.scalar(select(func.count()).select_from(statement.subquery()))
                results = connection.execute(
                    statement.order_by(products.c.product_name, products.c.product_id).offset((page - 1) * 12).limit(12)
                ).mappings().all()
        except SQLAlchemyError:
            app.logger.warning("Catalog query failed", exc_info=False)
            if api_request():
                return jsonify(error="상품 정보를 불러오지 못했어요."), 503
            flash("상품 정보를 불러오지 못했어요. 카탈로그 DB 설정을 확인해 주세요.", "error")
            total, results = 0, []
        fictional = bool(results) and all(row["source_dataset_id"] == 0 for row in results)
        if api_request():
            return jsonify(total=total, funds=[dict(row) for row in results], page=page, has_next=page * 12 < total)
        return render_template(
            "funds.html", question=question, product_type=product_type, risk=risk,
            fund_types=FUND_TYPES, risk_options=RISK_OPTIONS, total=total, results=results, page=page,
            fictional=fictional,
        )

    @app.post("/api/recommend")
    @login_required
    def recommend():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not payload.keys() <= {"question", "product_type", "product_ids"}:
            return jsonify(error="비교할 질문과 상품 범위를 JSON으로 보내 주세요."), 400
        question = payload.get("question")
        if not isinstance(question, str) or not question.strip() or len(question) > 500:
            return jsonify(error="비교 질문을 1~500자로 입력하세요."), 400
        product_type, product_ids = payload.get("product_type"), payload.get("product_ids")
        if (product_type is None) == (product_ids is None):
            return jsonify(error="상품 유형 하나 또는 서로 다른 상품 ID 두 개를 선택하세요."), 400
        if product_type is not None and product_type not in FUND_TYPES:
            return jsonify(error="지원하는 상품 유형을 선택하세요."), 400
        if product_ids is not None and (
            not isinstance(product_ids, list) or len(product_ids) != 2
            or any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value) for value in product_ids)
            or len(set(product_ids)) != 2
        ):
            return jsonify(error="서로 다른 상품 ID 두 개를 보내 주세요."), 400
        return model_response(lambda service: service.recommend(question, product_ids=product_ids, product_type=product_type))

    @app.post("/api/conversation")
    @login_required
    def conversation():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not payload.keys() <= {"message", "conversation_token"}:
            return jsonify(error="대화 메시지를 JSON으로 보내 주세요."), 400
        message = payload.get("message")
        if not isinstance(message, str) or not message.strip() or len(message) > MAX_MESSAGE_LENGTH:
            return jsonify(error=f"메시지를 1~{MAX_MESSAGE_LENGTH:,}자로 입력해 주세요."), 400
        state = Conversation()
        token = payload.get("conversation_token")
        auth_digest = session_digest(session["auth_session"])
        if token is not None:
            try:
                if not isinstance(token, str) or len(token) > 4096:
                    raise BadData("Invalid conversation token")
                previous = conversation_tokens.loads(token, max_age=30 * 60)
                if previous["session"] != auth_digest:
                    raise BadData("Conversation belongs to another session")
                state = Conversation.from_dict(previous["state"])
            except (BadData, TypeError, KeyError):
                return jsonify(error="대화가 만료됐어요. 새 대화를 시작해 주세요.", code="conversation_expired"), 400

        def reply(service):
            result = conversation_turn(service, state, message)
            return {**result, "conversation_token": conversation_tokens.dumps({"session": auth_digest,
                                                                                "state": asdict(state)})}

        return model_response(reply)

    def model_response(handler):
        if not recommendation_lock.acquire(blocking=False):
            return jsonify(error="다른 비교 요청을 처리 중입니다. 잠시 후 다시 시도해 주세요."), 503, {"Retry-After": "1"}
        started = perf_counter()
        request_id = secrets.token_hex(12)
        try:
            result = handler(get_recommender())
            version = app.config["CATALOG_VERSION"] or ("unversioned" if os.getenv("URFUND_CATALOG_URL") else "aihub-71938-local")
            app.logger.info("recommend id=%s status=%s model=%s catalog=%s ms=%d", request_id,
                            result["status"], recommendation_version, version, int((perf_counter() - started) * 1000))
            return jsonify(**result, request_id=request_id, catalog_version=version,
                           catalog_as_of=app.config["CATALOG_AS_OF"], model_version=recommendation_version)
        except ValueError as error:
            return jsonify(error=str(error), request_id=request_id), 400
        except (SQLAlchemyError, OSError, RuntimeError) as error:
            app.logger.warning("recommend id=%s failed type=%s", request_id, type(error).__name__)
            return jsonify(error="비교 서비스를 사용할 수 없습니다.", request_id=request_id), 503
        finally:
            recommendation_lock.release()

    @app.post("/api/account")
    @app.route("/account", methods=["GET", "POST"])
    @login_required
    def account():
        if request.method == "POST":
            display_name = field("display_name").strip()
            current = field("current_password")
            replacement = field("new_password")
            error = None
            if not 1 <= len(display_name) <= 40:
                error = "표시 이름을 1~40자로 입력해 주세요."
            elif replacement:
                limited = check_attempt("password_change", app.config["ACCOUNT_LOGIN_ATTEMPTS"],
                                        rate_key("account", g.member["username"]))
                if limited:
                    return limited
                if not verify_password(g.member["password_hash"], current):
                    error = "현재 비밀번호를 확인해 주세요."
                else:
                    error = password_error(replacement, g.member["username"], password_blocklist)
            if not error:
                changes = {"display_name": display_name}
                version = g.member["session_version"]
                if replacement:
                    changes.update(password_hash=hash_password(replacement),
                                   session_version=member_columns.session_version + 1)
                changed = member_store.update(
                    member_columns.id == g.member["id"], member_columns.active == 1,
                    member_columns.session_version == version, **changes,
                )
                if replacement and changed:
                    open_member_session(g.member["id"], version + 1)
                    member_store.clear_attempts("password_change", rate_key("account", g.member["username"]))
                    app.logger.info("account audit action=password_changed member_id=%s", g.member["id"])
                if not changed:
                    if api_request():
                        return jsonify(error="다시 로그인해 주세요."), 401
                    return redirect(url_for("login"))
                return outcome("계정 정보를 저장했어요.", "account")
            response = outcome(error, "account", 400)
            if response:
                return response
        return render_template("account.html")

    @app.get("/api/admin/members")
    @app.get("/admin/members")
    @admin_required
    def members():
        rows = member_store.list_members()
        app.logger.info("member audit action=list actor_id=%s count=%s", g.member["id"], len(rows))
        if api_request():
            return jsonify(members=[member_payload(row) for row in rows])
        return render_template("members.html", members=rows)

    @app.post("/api/admin/members/<int:member_id>/status")
    @app.post("/admin/members/<int:member_id>/status")
    @admin_required
    def member_status(member_id):
        action = field("action")
        if action not in ("enable", "disable"):
            if api_request():
                return jsonify(error="회원 상태 값이 올바르지 않습니다."), 400
            abort(400)
        target = member_store.find(member_columns.id == member_id)
        if target is None:
            if api_request():
                return jsonify(error="회원을 찾을 수 없습니다."), 404
            abort(404)
        if target["role"] == "admin":
            abort(403)
        new_active = int(action == "enable")
        changed = member_store.update(
            member_columns.id == member_id, member_columns.role == "member", member_columns.active != new_active,
            active=new_active, session_version=member_columns.session_version + 1,
        )
        app.logger.info("member audit action=%s actor_id=%s target_id=%s changed=%s",
                        action, g.member["id"], member_id, bool(changed))
        return outcome("회원 상태를 변경했어요.", "members")

    def provision(username, display_name, password, role):
        username, display_name = username.strip().lower(), display_name.strip()
        error = validated_account(username, display_name, password, password_blocklist)
        if error:
            raise click.ClickException(error)
        try:
            member_store.add(username, display_name, hash_password(password), role)
        except IntegrityError as error:
            raise click.ClickException("이미 사용 중인 아이디입니다.") from error
        click.echo("계정을 생성했어요.")

    @app.cli.command("create-admin")
    @click.option("--username", prompt="관리자 아이디")
    @click.option("--display-name", prompt="표시 이름")
    @click.password_option()
    def create_admin(username, display_name, password):
        provision(username, display_name, password, "admin")

    @app.cli.command("create-member")
    @click.option("--username", prompt="회원 아이디")
    @click.option("--display-name", prompt="표시 이름")
    @click.password_option()
    def create_member(username, display_name, password):
        provision(username, display_name, password, "member")

    @app.cli.command("import-members")
    @click.option("--source", type=click.Path(exists=True, dir_okay=False, path_type=Path), required=True)
    def import_members(source):
        if not member_store.remote:
            raise click.ClickException("대상 MariaDB를 URFUND_MEMBERS_URL에 설정하세요.")
        try:
            imported, skipped = member_store.import_sqlite_members(source)
        except (OSError, ValueError) as error:
            raise click.ClickException(str(error)) from None
        except SQLAlchemyError:
            raise click.ClickException("회원 이관을 완료하지 못했습니다. 원본 스키마와 대상 DB 권한을 확인하세요.") from None
        click.echo(f"회원 {imported}건 이관, 동일한 회원 {skipped}건 유지.")

    return app
