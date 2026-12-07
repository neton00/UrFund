"""WebAuthn verification for administrator operations."""

import hashlib
import json
from time import time
from urllib.parse import urlsplit

import click
from flask import Blueprint, abort, g, jsonify, redirect, render_template, request, session, url_for
from itsdangerous import BadData, URLSafeTimedSerializer
from sqlalchemy.exc import IntegrityError
from webauthn import (
    base64url_to_bytes, generate_authentication_options, generate_registration_options, options_to_json,
    verify_authentication_response, verify_registration_response,
)
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor, ResidentKeyRequirement,
    UserVerificationRequirement,
)

CHALLENGE_LIFETIME = 120
ENROLLMENT_LIFETIME = 600
ADMIN_VERIFICATION_LIFETIME = 300


def register_admin_passkeys(app, store, *, production, login_required, rate_limit):
    origin = app.config["ADMIN_PASSKEY_ORIGIN"].rstrip("/")
    url = urlsplit(origin)
    local = not production and url.scheme == "http" and url.hostname == "localhost"
    if not ((url.scheme == "https" or local) and url.hostname and not any((
        url.path, url.query, url.fragment, url.username is not None, url.password is not None,
    ))):
        raise ValueError("URFUND_ADMIN_PASSKEY_ORIGIN에 서비스 HTTPS 주소를 설정하세요.")
    rp_id = url.hostname
    required = UserVerificationRequirement.REQUIRED
    enrollment = URLSafeTimedSerializer(app.secret_key, salt=f"admin-passkey-enrollment:{store.session_scope}")
    blueprint = Blueprint("admin_passkeys", __name__)

    def enrollment_identity(member):
        return {"member": member["id"], "version": member["session_version"], "origin": origin}

    def user_handle(member):
        return hashlib.sha256(f'{store.session_scope}:{member["id"]}'.encode()).digest()

    def passkey_admin():
        if g.member["role"] != "admin":
            abort(403)
        return g.member

    @blueprint.get("/admin/passkey")
    @login_required
    def checkpoint():
        member = passkey_admin()
        if member["passkey_verified_until"] > int(time()):
            return redirect(url_for("members"))
        return render_template("admin_passkey.html", has_passkey=store.find_passkey(member["id"]) is not None)

    @blueprint.post("/api/admin/passkey/options")
    @login_required
    def options():
        member = passkey_admin()
        limited = rate_limit()
        if limited:
            return limited
        stored = store.find_passkey(member["id"])
        if stored is None:
            payload = request.get_json(silent=True)
            code = payload.get("enrollment_code") if isinstance(payload, dict) else None
            try:
                if not isinstance(code, str) or len(code) > 512:
                    raise BadData("Missing enrollment code")
                if enrollment.loads(code, max_age=ENROLLMENT_LIFETIME) != enrollment_identity(member):
                    raise BadData("Enrollment does not match the administrator")
            except BadData:
                return jsonify(error="유효한 패스키 등록 코드가 필요해요."), 403
            purpose = "register"
            public = generate_registration_options(
                rp_id=rp_id, rp_name="UrFund", user_name=member["username"], user_id=user_handle(member),
                user_display_name=member["display_name"], authenticator_selection=AuthenticatorSelectionCriteria(
                    resident_key=ResidentKeyRequirement.REQUIRED, user_verification=required,
                ),
            )
        else:
            purpose = "verify"
            public = generate_authentication_options(
                rp_id=rp_id, allow_credentials=[PublicKeyCredentialDescriptor(id=stored["credential_id"])],
                user_verification=required,
            )
        store.begin_passkey(session["auth_session"], purpose, public.challenge, int(time()), CHALLENGE_LIFETIME)
        return jsonify(purpose=purpose, options=json.loads(options_to_json(public)))

    @blueprint.post("/api/admin/passkey/finish")
    @login_required
    def finish():
        member = passkey_admin()
        limited = rate_limit()
        if limited:
            return limited
        payload = request.get_json(silent=True)
        credential = payload.get("credential") if isinstance(payload, dict) else None
        if not isinstance(credential, dict):
            return jsonify(error="패스키 응답을 확인해 주세요."), 400
        stored = store.find_passkey(member["id"])
        purpose = "register" if stored is None else "verify"
        handle = session["auth_session"]
        challenge = store.take_passkey_challenge(handle, purpose, int(time()))
        if challenge is None:
            return jsonify(error="패스키 요청이 만료됐어요. 다시 시작해 주세요."), 400
        expected = {"expected_challenge": challenge, "expected_rp_id": rp_id,
                    "expected_origin": origin, "require_user_verification": True}
        try:
            if stored is None:
                verified = verify_registration_response(credential=credential, **expected)
                if not (1 <= len(verified.credential_id) <= 1024 and 1 <= len(verified.credential_public_key) <= 8192):
                    return jsonify(error="패스키 등록 정보를 확인해 주세요."), 400
                saved = store.add_passkey(member["id"], member["session_version"], verified.credential_id,
                                          verified.credential_public_key, verified.sign_count)
            else:
                verified = verify_authentication_response(
                    credential=credential, credential_public_key=stored["public_key"],
                    credential_current_sign_count=stored["sign_count"], **expected,
                )
                returned_user = credential["response"].get("userHandle")
                if verified.credential_id != stored["credential_id"] or (
                    returned_user is not None and base64url_to_bytes(returned_user) != user_handle(member)
                ):
                    return jsonify(error="이 관리자 계정의 패스키를 사용해 주세요."), 403
                saved = store.update_passkey_counter(member["id"], stored["credential_id"], stored["sign_count"],
                                                     verified.new_sign_count)
        except (WebAuthnException, ValueError, TypeError, KeyError):
            return jsonify(error="패스키 검증에 실패했어요. 다시 시도해 주세요."), 403
        except IntegrityError:
            saved = False
        if not saved:
            return jsonify(error="관리자 인증 상태가 바뀌었어요. 다시 시도해 주세요."), 409
        store.mark_passkey_verified(handle, int(time()), ADMIN_VERIFICATION_LIFETIME)
        app.logger.info("member audit action=passkey_%s actor_id=%s", purpose, member["id"])
        return jsonify(next=url_for("members"))

    def find_admin_or_fail(username):
        columns = store.members.c
        admin = store.find(columns.username == username.strip().lower(), columns.role == "admin", columns.active == 1)
        if admin is None:
            raise click.ClickException("활성 관리자 계정을 확인해 주세요.")
        return admin

    @app.cli.command("issue-admin-passkey-code")
    @click.option("--username", prompt="관리자 아이디")
    def issue_code(username):
        admin = find_admin_or_fail(username)
        if store.find_passkey(admin["id"]) is not None:
            raise click.ClickException("이미 패스키가 등록되어 있어요. 교체가 필요하면 먼저 재설정하세요.")
        click.echo(enrollment.dumps(enrollment_identity(admin)))

    @app.cli.command("reset-admin-passkey")
    @click.option("--username", prompt="관리자 아이디")
    @click.confirmation_option(prompt="이 관리자의 패스키와 로그인 세션을 폐기할까요?")
    def reset_passkey(username):
        admin = find_admin_or_fail(username)
        store.reset_passkey(admin["id"])
        app.logger.info("member audit action=passkey_reset operator=cli target_id=%s", admin["id"])
        click.echo("패스키와 로그인 세션을 폐기했어요.")

    app.register_blueprint(blueprint)
