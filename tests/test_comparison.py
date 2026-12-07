import base64
import hashlib
import json
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import create_engine
from werkzeug.security import generate_password_hash

from src.fund_compare.catalog_db import metadata, products
from src.fund_compare.contrast import MATURITY, RISK
from src.fund_compare.intent import CLARIFY, TERM, Constraint, question_constraints, verify_intent
from src.fund_compare.member_db import MemberStore
from src.fund_compare.recommend import RecommendationService, check_explanation, comparison_text, facts_for
from src.fund_compare.theme_search import read_theme
from src.fund_compare.web_app import create_app


def fund(identifier, term, risk):
    return {
        "product_id": identifier * 64, "product_name": f"가상 펀드 {identifier}", "product_type": "채권형",
        "risk_grade": risk, "risk_grade_label": f"{risk}등급", "maturity_type": f"{term}개월",
        "protected_type": "가상 분류", "liquidity_conditions": "가상 조건", "tax_type": "가상 과세",
        "investment_strategy": "검색 검증용 가상 설명 원문", "source_dataset_id": 71938,
    }


class ConstrainedIntentTests(unittest.TestCase):
    def test_filters_convert_units_and_require_model_agreement(self):
        filters = question_constraints("만기가 2년 이내이고 위험등급 5등급 이상이 필요해요.")
        self.assertEqual(filters, (Constraint(TERM, "lte", 24), Constraint(RISK, "gte", 5)))
        partial = '{"priority":"risk_grade","constraints":[{"field":"maturity_months","op":"lte","value":24}]}'
        self.assertEqual(verify_intent(partial, filters), (CLARIFY, "unconfirmed_constraints"))

    def test_tolerated_duration_does_not_become_filter(self):
        self.assertEqual(question_constraints("3년쯤 묶여도 괜찮아요. 위험이 낮은 쪽이 좋아요."), ())

    def test_unsupported_hard_conditions(self):
        for question in ("4등급 전후를 보고 싶어요.", "중도 환매 가능 조건을 충족해야 해요.",
                         "가장 늦게 만기가 오는 쪽을 원해요."):
            with self.subTest(question=question):
                self.assertIsNone(question_constraints(question))

    def test_equal_risk_is_rendered_and_checked(self):
        candidates = [{"product_id": "P1", RISK: "4등급", MATURITY: "36개월"},
                      {"product_id": "P2", RISK: "4등급", MATURITY: "24개월"}]
        facts = facts_for(candidates, MATURITY)
        self.assertEqual(facts["selected_id"], "P2")
        self.assertEqual(facts["risk_relation"], "같음")
        text = comparison_text(facts)
        self.assertEqual(check_explanation(json.dumps({"explanation": text}), facts), text)
        self.assertIsNone(check_explanation(json.dumps({"explanation": text.replace("같습니다", "낮습니다")}), facts))

    def test_search_theme_requires_supported_label_and_original_phrase(self):
        question = "정부가 발행한 채권을 담고 싶어요."
        self.assertEqual(read_theme('{"theme":"국공채","phrase":"정부가 발행한 채권"}', question),
                         ("국공채", "정부가 발행한 채권"))
        self.assertIsNone(read_theme('{"theme":"국공채","phrase":"지자체 채권"}', question))
        self.assertIsNone(read_theme('{"theme":"정기예금","phrase":"정부가 발행한 채권"}', question))


class StubComparison(RecommendationService):
    def __init__(self, engine):
        self.engine = engine
        self.structured = True
        self.has_unconstrained_adapter = False

    def generate(self, example, max_tokens, *, unconstrained=False):
        if "comparison" in example["request"]:
            return json.dumps({"explanation": comparison_text(example["request"]["comparison"])})
        if "question_options" in example["request"]:
            return json.dumps({"question": example["request"]["question_options"][0]})
        question = example["request"]["question"]
        value = 12 if "12개월" in question else 24
        return json.dumps({"priority": RISK, "constraints": [{"field": TERM, "op": "lte", "value": value}]})

    def suggest_search_theme(self, question):
        phrase = "정부가 발행한 채권"
        return ("국공채", phrase) if phrase in question else None


class APIComparisonTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.environment = patch.dict("os.environ", {"URFUND_ENV": "development", "URFUND_CATALOG_URL": ""})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        root = Path(folder.name)
        db_path = root / "catalog.sqlite3"
        engine = create_engine(f"sqlite:///{db_path}")
        metadata.create_all(engine)
        self.long_strategy = (
            "가상 국공채 편입 전략입니다.\n"
            + "금리 환경과 채권 가격 변화에 따라 편입 종목의 비중을 조정합니다. " * 8
            + "투자전략의 마지막 문장입니다."
        )
        with engine.begin() as db:
            dividend = {**fund("d", 24, 3), "product_type": "주식형", "product_name": "가상 배당주 펀드"}
            government = {**fund("a", 24, 4), "investment_strategy": self.long_strategy}
            db.execute(products.insert(), [government, fund("b", 18, 3), fund("c", 60, 6), dividend])
        engine.dispose()
        self.app = create_app({
            "TESTING": True, "SECRET_KEY": "test-only", "CATALOG_DB": db_path,
            "MEMBERS_DB": root / "members.sqlite3", "MEMBERS_URL": None,
            "RECOMMENDER_FACTORY": StubComparison, "LOGIN_ATTEMPTS": 2,
        })
        self.client = self.app.test_client()
        self.credentials = {"username": "test_user", "display_name": "테스트", "password": "fake-project-password"}

    def csrf(self):
        return {"X-CSRFToken": self.client.get("/api/session").json["csrf_token"]}

    def login(self):
        self.assertEqual(self.client.post("/api/register", json=self.credentials, headers=self.csrf()).status_code, 201)
        self.assertEqual(self.client.post("/api/login", json=self.credentials, headers=self.csrf()).status_code, 200)

    def request_comparison(self, question):
        return self.client.post("/api/recommend", json={"question": question, "product_type": "채권형"}, headers=self.csrf())

    def request_conversation(self, message, token=None):
        response = self.client.post("/api/conversation", json={"message": message, "conversation_token": token}, headers=self.csrf())
        self.assertEqual(response.status_code, 200)
        return response.json

    def test_api_filters_before_ranking_and_restricts_fields(self):
        question = "만기 24개월 이내이고 위험이 낮은 쪽이 좋아요."
        self.assertEqual(self.request_comparison(question).status_code, 401)
        self.login()
        response = self.request_comparison(question)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["status"], "ok")
        self.assertEqual(response.json["selected_risk_grade"], 4)
        self.assertEqual(response.json["selected_maturity_months"], 24)
        self.assertTrue(all(fund["protected_type"] for fund in response.json["candidates"]))
        self.assertTrue(response.json["request_id"])
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(self.client.get("/api/funds?risk=invalid").status_code, 400)
        self.assertNotIn("investment_strategy", self.client.get("/api/funds").json["funds"][0])

    def test_api_distinguishes_no_candidate_and_clarification(self):
        self.login()
        result = self.request_comparison("만기 12개월 이내이고 위험이 낮으면 좋겠어요.")
        self.assertEqual(result.json["status"], "no_match")
        result = self.request_comparison("중도 환매가 가능하고 위험이 낮으면 좋겠어요.")
        self.assertEqual(result.json["status"], CLARIFY)
        self.assertNotIn("candidates", result.json)

    def test_login_limit_and_closed_registration(self):
        self.app.config["OPEN_REGISTRATION"] = False
        self.assertEqual(self.client.post("/api/register", json=self.credentials, headers=self.csrf()).status_code, 403)
        codes = [self.client.post("/api/login", json=self.credentials, headers=self.csrf()).status_code for _ in range(3)]
        self.assertEqual(codes, [401, 401, 429])

    def test_login_account_limit_tracks_one_account_across_client_addresses(self):
        self.app.config["ACCOUNT_LOGIN_ATTEMPTS"] = 2
        for suffix, expected in ((1, 401), (2, 401), (3, 429)):
            reply = self.client.post("/api/login", json=self.credentials, headers=self.csrf(),
                                     environ_overrides={"REMOTE_ADDR": f"192.0.2.{suffix}"})
            self.assertEqual(reply.status_code, expected)

    def test_logout_deletes_the_server_session_and_sends_security_headers(self):
        self.login()
        store = MemberStore(self.app.config["MEMBERS_DB"])
        self.addCleanup(store.engine.dispose)
        with store.engine.connect() as db:
            self.assertEqual(len(db.execute(store.sessions.select()).all()), 1)
        reply = self.client.post("/api/logout", json={}, headers=self.csrf())
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.headers["Cache-Control"], "no-store")
        self.assertIn("frame-ancestors 'none'", reply.headers["Content-Security-Policy"])
        with store.engine.connect() as db:
            self.assertEqual(db.execute(store.sessions.select()).all(), [])
        self.assertIsNone(self.client.get("/api/session").json["member"])

    def test_password_change_rejects_weak_password_and_keeps_the_current_login(self):
        self.login()
        account = {"display_name": "테스트", "current_password": self.credentials["password"]}
        for weak in ("short-password", "passwordpassword"):
            response = self.client.post("/api/account", json={**account, "new_password": weak}, headers=self.csrf())
            self.assertEqual(response.status_code, 400)
        response = self.client.post("/api/account", json={**account, "new_password": "new-long-demo-password"},
                                    headers=self.csrf())
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(self.client.get("/api/session").json["member"])
        store = MemberStore(self.app.config["MEMBERS_DB"])
        self.addCleanup(store.engine.dispose)
        self.assertTrue(store.find(store.members.c.username == self.credentials["username"])["password_hash"]
                        .startswith("$argon2id$"))

    def test_legacy_account_logs_in_and_is_rehashed(self):
        store = MemberStore(self.app.config["MEMBERS_DB"])
        self.addCleanup(store.engine.dispose)
        legacy = {"username": "legacy_user", "password": "legacy-pass"}
        store.add(legacy["username"], "기존 회원", generate_password_hash(legacy["password"]))

        response = self.client.post("/api/login", json=legacy, headers=self.csrf())

        self.assertEqual(response.status_code, 200)
        member = store.find(store.members.c.username == legacy["username"])
        self.assertTrue(member["password_hash"].startswith("$argon2id$"))
        self.assertIsNotNone(self.client.get("/api/session").json["member"])

    def test_admin_passkey_registration_and_step_up(self):
        self.app = create_app({**self.app.config, "ADMIN_PASSKEY_ORIGIN": "http://localhost", "LOGIN_ATTEMPTS": 8})
        self.client = self.app.test_client()
        self.login()
        self.assertEqual(self.client.get("/api/admin/members").status_code, 403)
        self.assertEqual(self.client.post("/api/admin/passkey/options", json={}, headers=self.csrf()).status_code, 403)
        runner = self.app.test_cli_runner()
        admin = {"username": "demo_admin", "password": "demo-admin-local-password"}
        created = runner.invoke(args=["create-admin", "--username", admin["username"], "--display-name", "관리자",
                                      "--password", admin["password"]])
        self.assertEqual(created.exit_code, 0)

        self.client = self.app.test_client()
        self.assertEqual(self.client.post("/api/login", json=admin, headers=self.csrf()).status_code, 200)
        self.assertEqual(self.client.get("/api/admin/members").status_code, 403)
        self.assertEqual(self.client.post("/api/admin/passkey/options", json={}, headers=self.csrf()).status_code, 403)
        code = runner.invoke(args=["issue-admin-passkey-code", "--username", admin["username"]])
        self.assertEqual(code.exit_code, 0)
        registration = self.client.post("/api/admin/passkey/options", json={"enrollment_code": code.output.strip()},
                                        headers=self.csrf())
        self.assertEqual(registration.status_code, 200)
        self.assertEqual(registration.json["purpose"], "register")

        def encode(data):
            return base64.urlsafe_b64encode(data).decode().rstrip("=")

        def client_data(kind, challenge):
            return json.dumps({"type": kind, "challenge": challenge, "origin": "http://localhost"}).encode()

        private_key = ec.generate_private_key(ec.SECP256R1())
        public_key = private_key.public_key().public_numbers()
        cose_key = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: public_key.x.to_bytes(32, "big"),
                                -3: public_key.y.to_bytes(32, "big")})
        credential_id = secrets.token_bytes(32)
        credential = {"id": encode(credential_id), "rawId": encode(credential_id), "type": "public-key"}
        rp_hash = hashlib.sha256(b"localhost").digest()
        auth_data = rp_hash + b"\x45" + bytes(20) + len(credential_id).to_bytes(2, "big") + credential_id + cose_key
        attestation = cbor2.dumps({"fmt": "none", "authData": auth_data, "attStmt": {}})
        registered = self.client.post("/api/admin/passkey/finish", headers=self.csrf(), json={"credential": {
            **credential, "response": {"attestationObject": encode(attestation), "clientDataJSON": encode(client_data(
                "webauthn.create", registration.json["options"]["challenge"],
            ))},
        }})
        self.assertEqual(registered.status_code, 200)
        self.assertEqual(self.client.get("/api/admin/members").status_code, 200)

        self.client = self.app.test_client()
        self.assertEqual(self.client.post("/api/login", json=admin, headers=self.csrf()).status_code, 200)
        self.assertEqual(self.client.get("/api/admin/members").status_code, 403)
        assertion = self.client.post("/api/admin/passkey/options", json={}, headers=self.csrf())
        self.assertEqual(assertion.status_code, 200)
        self.assertEqual(assertion.json["purpose"], "verify")
        data = client_data("webauthn.get", assertion.json["options"]["challenge"])
        auth_data = rp_hash + b"\x05" + (1).to_bytes(4, "big")
        signature = private_key.sign(auth_data + hashlib.sha256(data).digest(), ec.ECDSA(hashes.SHA256()))
        verified = self.client.post("/api/admin/passkey/finish", headers=self.csrf(), json={"credential": {
            **credential, "response": {"authenticatorData": encode(auth_data), "clientDataJSON": encode(data),
                                        "signature": encode(signature)},
        }})
        self.assertEqual(verified.status_code, 200)
        self.assertEqual(self.client.get("/api/admin/members").status_code, 200)

    def test_conversation_applies_preferences_over_multiple_turns(self):
        self.login()
        first = self.request_conversation("안정적으로 수익을 얻고 싶어요." + " 투자에 익숙하지 않아요." * 50)
        self.assertEqual(first["status"], "followup")
        self.assertIn("최대", first["message"])
        self.assertEqual(first["criteria"]["candidate_count"], 2)

        second = self.request_conversation("2년 정도요", first["conversation_token"])
        self.assertEqual(second["status"], "followup")
        self.assertEqual(second["criteria"]["candidate_count"], 1)

        third = self.request_conversation("채권형", second["conversation_token"])
        self.assertEqual(third["status"], "single_match")
        self.assertEqual(third["criteria"]["candidate_count"], 1)
        self.assertEqual(third["constraints"], [{"field": TERM, "op": "lte", "value": 24}])
        self.assertEqual(third["candidates"][0]["risk_grade_label"], "4등급")
        self.assertEqual(third["candidates"][0]["protected_type"], "가상 분류")
        self.assertIn("보통위험", third["message"])

    def test_conversation_answers_natural_replies_and_product_followups(self):
        self.login()
        first = self.request_conversation("원금 손실 적은 상품 추천해줘")
        horizon = self.request_conversation("한 5년?", first["conversation_token"])
        self.assertIn("전체 유형", horizon["suggestions"])
        self.assertEqual(horizon["criteria"]["constraints"], [{"field": TERM, "op": "lte", "value": 60}])
        repeated = self.request_conversation("5년이라니깐?", horizon["conversation_token"])
        self.assertEqual(repeated["criteria"], horizon["criteria"])

        shorter = self.request_conversation("최대 24개월", repeated["conversation_token"])
        about = self.request_conversation("너 누구야", shorter["conversation_token"])
        self.assertIn("저는 UrFund", about["message"])
        self.assertEqual(about["criteria"], shorter["criteria"])
        comparison = self.request_conversation("전체 알려줘", about["conversation_token"])
        self.assertEqual(comparison["status"], "single_match")
        self.assertTrue(comparison["criteria"]["scope_answered"])
        self.assertIsNone(comparison["criteria"]["product_type"])

        explanation = self.request_conversation("어떤 상품이야 ?", comparison["conversation_token"])
        self.assertIn(self.long_strategy, explanation["message"])
        self.assertIn("AI Hub 금융상품·서비스 및 소비자 특성 데이터", explanation["message"])
        self.assertNotIn("candidates", explanation)

        high_risk = self.request_conversation("주식형", explanation["conversation_token"])
        self.assertEqual(high_risk["status"], "no_match")
        self.assertIn("가장 낮은 후보도 3등급", high_risk["message"])
        self.assertIn("전체 유형", high_risk["suggestions"])
        self.assertNotIn("candidates", high_risk)
        no_candidate = self.request_conversation("어떤 상품이야?", high_risk["conversation_token"])
        self.assertNotIn("가상 국공채 편입 전략", no_candidate["message"])

    def test_conversation_asks_for_the_missing_maturity_unit(self):
        self.login()
        for reply, confirmation, months in (
            ("3 정도면 괜찮을 것 같은데요?", "년이요", 36),
            ("3 정도만 괜찮다", "개월이요", 3),
            ("한 3 정도?", "최대 2년", 24),
        ):
            with self.subTest(reply=reply, confirmation=confirmation):
                first = self.request_conversation("원금 손실 적은 상품 추천해줘")
                ask_unit = self.request_conversation(reply, first["conversation_token"])
                self.assertEqual(ask_unit["status"], "followup")
                self.assertIn("3개월과 3년", ask_unit["message"])
                self.assertEqual(ask_unit["suggestions"], ["3개월", "3년"])
                self.assertEqual(ask_unit["criteria"], first["criteria"])
                applied = self.request_conversation(confirmation, ask_unit["conversation_token"])
                self.assertEqual(applied["criteria"]["constraints"], [{"field": TERM, "op": "lte", "value": months}])
                self.assertIn("전체 유형", applied["suggestions"])

    def test_conversation_accepts_free_text_for_all_product_types(self):
        self.login()
        first = self.request_conversation("원금 손실 적은 상품 추천해줘")
        scope = self.request_conversation("최대 24개월", first["conversation_token"])
        self.assertIn("전체 유형", scope["suggestions"])

        for message in (
            "전체에서 비교해봐", "일단 전체에서 한 번 비교해 봐요", "종류 가리지 말고 찾아줘",
            "아무거나 괜찮아요", "유형은 딱히 상관없어요", "전체 유형",
        ):
            with self.subTest(message=message):
                result = self.request_conversation(message, scope["conversation_token"])
                self.assertEqual(result["status"], "single_match")
                self.assertTrue(result["criteria"]["scope_answered"])
                self.assertIsNone(result["criteria"]["product_type"])
                self.assertEqual(result["criteria"]["constraints"], scope["criteria"]["constraints"])

        for message in ("전체에서 비교하지 마", "전체 유형이 뭐예요?", "주식형 빼고 전체에서 비교해봐"):
            with self.subTest(message=message):
                result = self.request_conversation(message, scope["conversation_token"])
                self.assertEqual(result["status"], "followup")
                self.assertFalse(result["criteria"]["scope_answered"])

    def test_search_and_conversation_keep_dividend_scope(self):
        self.login()
        funds = self.client.get("/api/funds?q=배당%20주").json
        self.assertEqual(funds["total"], 1)
        self.assertEqual(funds["funds"][0]["product_type"], "주식형")
        first = self.request_conversation("배당주 펀드를 비교하고 싶어요.")
        self.assertEqual(first["status"], "followup")
        self.assertEqual(first["criteria"]["keyword"], "배당주")
        self.assertIsNone(first["criteria"]["priority"])
        self.assertEqual(first["criteria"]["candidate_count"], 1)

    def test_implicit_search_theme_previews_matching_rows_before_confirmation(self):
        self.login()
        suggestion = self.request_conversation("정부가 발행한 채권을 담고 싶어요.")
        self.assertEqual(suggestion["followup_source"], "catalog_search")
        self.assertEqual(suggestion["criteria"]["keyword"], "국공채")
        self.assertEqual(suggestion["criteria"]["candidate_count"], 1)
        self.assertNotIn("candidates", suggestion)
        accepted = self.request_conversation("이 주제로 비교", suggestion["conversation_token"])
        self.assertEqual(accepted["criteria"]["keyword"], "국공채")
        self.assertEqual(accepted["criteria"]["candidate_count"], 1)
        self.assertIn("위험이 낮은 쪽이 좋아요", accepted["suggestions"])

    def test_unsupported_conversation_waits_for_consent(self):
        self.login()
        first = self.request_conversation("중도 환매가 되고 안정적인 상품을 추천해 주세요.")
        second = self.request_conversation("최대 24개월", first["conversation_token"])
        self.assertEqual(second["status"], "followup")
        self.assertIn("확인하기", second["message"])
        self.assertNotIn("candidates", second)

    def test_requested_return_threshold_is_not_replaced_with_risk_preference(self):
        self.login()
        for message in ("안정적으로 연 5% 이상 얻고 싶어요.", "원금 손실 없이 수익을 내고 싶어요."):
            reply = self.request_conversation(message)
            self.assertEqual(reply["status"], "followup")
            self.assertIn("확인하기", reply["message"])
            self.assertNotIn("candidates", reply)

    def test_conversation_rejects_modified_tokens(self):
        self.login()
        first = self.request_conversation("안정적인 상품을 보고 싶어요.")
        response = self.client.post("/api/conversation", json={"message": "최대 24개월",
                                    "conversation_token": first["conversation_token"] + "abc"}, headers=self.csrf())
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json["code"], "conversation_expired")


if __name__ == "__main__":
    unittest.main()
