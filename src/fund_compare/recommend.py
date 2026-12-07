"""Compare two catalog funds and generate a fact-checked Korean explanation."""

import json
import re
from dataclasses import asdict
from pathlib import Path

from sqlalchemy import select

from .catalog_db import catalog_search_condition, open_catalog, products
from .common import parser, read_config
from .contrast import MATURITY, RISK, grade, months
from .intent import CLARIFY, TERM, clarified_filter_example, intent_example, question_constraints, verify_intent
from .theme_search import read_theme, theme_example

PRIORITY_PROMPT = (
    "고객 질문에서 명시적으로 우선하는 비교 기준 하나를 판별한다. "
    "손실 위험이 더 낮은 쪽을 우선하면 risk_grade, 더 짧은 만기를 우선하면 maturity_type이다. "
    "우선순위가 없거나, 다른 기준 또는 수치 제한을 적용해야 하면 needs_clarification이다. "
    '출력은 {"priority":"기준"} 형식의 JSON 하나다.'
)
EXPLANATION_PROMPT = (
    "확정된 펀드 비교 사실을 읽고, 선택 상품의 장점과 다른 비교 결과를 한 문장으로 설명한다. "
    "선택 상품과 비교 상품의 ID를 쓰고, 위험과 만기를 모두 비교한다. "
    "우선 기준을 문장 앞에 둔다. 입력에 주어진 비교 방향을 그대로 사용한다. "
    '형식 예시는 {"explanation":"P1은 P2보다 위험이 낮지만 만기가 깁니다."}이다. '
    "ID와 각각의 비교 방향은 예시가 아니라 실제 입력을 따른다. JSON 하나만 출력한다."
)
_AMOUNT = r"(?:\d+(?:\.\d+)?|(?<![가-힣])(?:한|두|세|네|반))\s*(?:개월|달|년|등급)"
_EXACT_CONDITION = re.compile(
    rf"(?:최대|최소|정확히|딱)\s*{_AMOUNT}|"
    rf"{_AMOUNT}\s*(?:이내|이하|이상|미만|초과|까지만|까지|내로|짜리|인\s|이고|이면|만기)"
)
_LONG_MATURITY_REQUEST = re.compile(
    r"(?:만기|(?:운용|투자|계약)\s*기간)[^,.!?\n]{0,24}?"
    r"(?:긴|늦은)\s*(?:쪽|상품|후보|걸)(?:이|를|을|으로|로)?\s*(?:만\s*)?"
    r"(?:골라|고르|찾아|찾고|보고|추천|원해|원하|알려|부탁)"
)


def requires_clarification(question):
    return bool(_EXACT_CONDITION.search(question) or _LONG_MATURITY_REQUEST.search(question))


def priority_example(question):
    return {"system_prompt": PRIORITY_PROMPT, "request": {"question": question}}


def read_value(text, key):
    try:
        result = json.loads(text)
    except json.JSONDecodeError:
        return None
    if isinstance(result, dict) and result.keys() == {key} and isinstance(result[key], str):
        return result[key]
    return None


def read_priority(text):
    value = read_value(text, "priority")
    return value if value in (RISK, MATURITY, CLARIFY) else None


def facts_for(candidates, priority):
    if len(candidates) != 2 or priority not in (RISK, MATURITY):
        raise ValueError("비교할 상품 두 개와 위험 또는 만기 우선 기준이 필요합니다.")
    first, second = candidates
    first_term, second_term = (months(item[MATURITY]) for item in candidates)
    first_grade, second_grade = (grade(item[RISK]) for item in candidates)
    if not first_term or not second_term:
        raise ValueError("두 상품의 확정 만기 기간이 필요합니다.")
    if priority == RISK:
        first_wins = (-first_grade, first_term) <= (-second_grade, second_term)
    else:
        first_wins = (first_term, -first_grade) <= (second_term, -second_grade)
    selected = first if first_wins else second
    other = second if selected is first else first
    selected_grade, other_grade = (first_grade, second_grade) if first_wins else (second_grade, first_grade)
    selected_term, other_term = (first_term, second_term) if first_wins else (second_term, first_term)
    return {
        "priority": priority,
        "selected_id": selected["product_id"],
        "other_id": other["product_id"],
        "risk_relation": "같음" if selected_grade == other_grade else "낮음" if selected_grade > other_grade else "높음",
        "maturity_relation": "같음" if selected_term == other_term else "짧음" if selected_term < other_term else "길음",
        "selected_risk_grade": selected_grade,
        "other_risk_grade": other_grade,
        "selected_maturity_months": selected_term,
        "other_maturity_months": other_term,
    }


def explanation_example(facts):
    return {"system_prompt": EXPLANATION_PROMPT, "request": {"comparison": facts}}


def comparison_text(facts, *, conjunction=None):
    risk = ("위험이", {"낮음": "낮", "높음": "높", "같음": "같"}[facts["risk_relation"]])
    maturity = ("만기가", {"짧음": "짧", "길음": "길", "같음": "같"}[facts["maturity_relation"]])
    lead, end = (risk, maturity) if facts["priority"] == RISK else (maturity, risk)
    if conjunction is None:
        tradeoff = facts["risk_relation"] == "높음" or facts["maturity_relation"] == "길음"
        conjunction = "지만" if tradeoff else "고"
    ending = "깁니다" if end[1] == "길" else f"{end[1]}습니다"
    particle = "은" if facts["selected_id"] == "P1" else "는"
    return f'{facts["selected_id"]}{particle} {facts["other_id"]}보다 {lead[0]} {lead[1]}{conjunction} {end[0]} {ending}.'


def check_explanation(text, facts):
    answer = read_value(text, "explanation")
    if answer is None:
        return None
    answer = " ".join(answer.split())
    accepted = [comparison_text(facts)]
    if facts["risk_relation"] == "높음" or facts["maturity_relation"] == "길음":
        accepted.append(comparison_text(facts, conjunction="고"))
    answer = answer.rstrip(".") + "."
    for candidate in accepted:
        subject, _, clause = candidate.partition(" ")
        alternate_particle = "는" if subject.endswith("은") else "은"
        if answer in (candidate, f"{subject[:-1]}{alternate_particle} {clause}"):
            return answer
    return None


def comparison_query():
    return select(
        products.c.product_id, products.c.product_name, products.c.product_type,
        products.c.risk_grade_label, products.c.maturity_type, products.c.protected_type,
        products.c.source_dataset_id,
    )


def read_comparison_rows(engine, *, product_type=None, keyword=None):
    statement = comparison_query()
    if product_type:
        statement = statement.where(products.c.product_type == product_type)
    if keyword:
        statement = statement.where(catalog_search_condition(keyword, use_theme_aliases=True))
    with engine.connect() as connection:
        return connection.execute(statement).mappings().all()


def read_catalog_scope(engine, *, product_ids=None, product_type=None):
    if (product_ids is None) == (product_type is None):
        raise ValueError("상품 ID 두 개 또는 상품 유형 하나를 지정하세요.")
    if product_ids is None:
        return read_comparison_rows(engine, product_type=product_type)
    with engine.connect() as connection:
        if len(product_ids) != 2 or len(set(product_ids)) != 2:
            raise ValueError("서로 다른 상품 ID 두 개를 지정하세요.")
        rows = connection.execute(comparison_query().where(products.c.product_id.in_(product_ids))).mappings()
        by_id = {row["product_id"]: row for row in rows}
        if len(by_id) != 2:
            raise ValueError("카탈로그에서 상품 두 개를 모두 찾을 수 없습니다.")
        return [by_id[identifier] for identifier in product_ids]


def with_aliases(candidates):
    return [
        {**row, "catalog_id": row["product_id"], "product_id": f"P{index}", RISK: row["risk_grade_label"]}
        for index, row in enumerate(candidates, start=1)
    ]


def catalog_candidates(engine, *, product_ids=None, product_type=None):
    """Preserve the original fixed-contrast candidate selection for past experiments."""
    rows = read_catalog_scope(engine, product_ids=product_ids, product_type=product_type)
    if product_ids is not None:
        return with_aliases(rows)
    eligible = [(row, months(row[MATURITY])) for row in rows]
    ranked = sorted((row for row in eligible if row[1]), key=lambda item: (
        item[1], -grade(item[0]["risk_grade_label"]), item[0]["product_id"],
    ))
    if not ranked:
        raise ValueError("이 상품 유형에서 확정 만기를 비교할 수 없습니다.")
    safest, safest_months = min(ranked, key=lambda item: -grade(item[0]["risk_grade_label"]))
    safest_grade = grade(safest["risk_grade_label"])
    shortest = next((item for item, term in ranked
                     if term != safest_months and grade(item["risk_grade_label"]) != safest_grade), None)
    if shortest is None:
        raise ValueError("이 상품 유형에서 위험과 만기가 다른 비교 후보를 찾지 못했습니다.")
    return with_aliases([safest, shortest])


def eligible_catalog_rows(rows, constraints):
    eligible = []
    for row in rows:
        term = months(row[MATURITY])
        risk = grade(row["risk_grade_label"])
        attributes = {TERM: term, RISK: risk}
        if term and all(condition.accepts(attributes[condition.field]) for condition in constraints):
            eligible.append((row, risk, term))
    return eligible


def ranked_eligible_candidates(eligible, priority):
    if len(eligible) < 2:
        return with_aliases([item[0] for item in eligible])

    risk_order = sorted(eligible, key=lambda item: (-item[1], item[2], item[0]["product_id"]))
    term_order = sorted(eligible, key=lambda item: (item[2], -item[1], item[0]["product_id"]))
    if risk_order[0] == term_order[0]:
        order = risk_order if priority == RISK else term_order
        pair = order[:2]
    else:
        pair = [risk_order[0], term_order[0]]
    return with_aliases([item[0] for item in pair])


class RecommendationService:
    def __init__(self, engine, model_settings, adapter, *, structured=False):
        from .modeling import load_for_generation

        self.engine = engine
        self.structured = structured
        self.model, self.tokenizer, self.device = load_for_generation(model_settings, adapter)
        older = Path(adapter).parent.parent / "grounded" / "checkpoint" if structured and adapter else None
        self.has_unconstrained_adapter = older is not None and (older / "adapter_model.safetensors").is_file()
        if self.has_unconstrained_adapter:
            self.model.load_adapter(older, adapter_name="unconstrained")
        search = Path(adapter).parent.parent / "catalog_search" / "checkpoint" if structured and adapter else None
        self.has_search_adapter = search is not None and (search / "adapter_model.safetensors").is_file()
        if self.has_search_adapter:
            self.model.load_adapter(search, adapter_name="catalog_search")

    def generate(self, example, max_tokens, *, unconstrained=False):
        from .modeling import generate_batch

        if self.has_unconstrained_adapter or self.has_search_adapter:
            self.model.set_adapter("unconstrained" if unconstrained else "default")
        return generate_batch([example], self.model, self.tokenizer, self.device, max_tokens)[0]

    def suggest_search_theme(self, question):
        if not getattr(self, "has_search_adapter", False):
            return None
        from .modeling import generate_batch

        self.model.set_adapter("catalog_search")
        result = generate_batch([theme_example(question)], self.model, self.tokenizer, self.device, 96)[0]
        return read_theme(result, question)

    def recommend(self, question, *, product_ids=None, product_type=None):
        if not isinstance(question, str) or not question.strip() or len(question) > 500:
            raise ValueError("비교 질문을 1~500자로 입력하세요.")
        question = question.strip()
        if self.structured:
            return self.recommend_constrained(question, product_ids=product_ids, product_type=product_type)
        priority = CLARIFY if requires_clarification(question) else read_priority(
            self.generate(priority_example(question), 24)
        )
        if priority in (None, CLARIFY):
            return {"status": CLARIFY, "message": "낮은 위험과 짧은 만기 중 어느 조건이 더 중요한가요?"}

        candidates = catalog_candidates(self.engine, product_ids=product_ids, product_type=product_type)
        return self.explain(candidates, priority, {})

    def recommend_constrained(self, question, *, product_ids, product_type):
        priority, filters, reason = self.route(question)
        if reason:
            messages = {
                "unsupported_condition": "적용할 수 없는 조건이 있어요. 확정 만기와 위험등급 기준으로 다시 알려 주세요.",
                "unconfirmed_constraints": "필수 조건을 확인하지 못했어요. 만기와 위험등급 조건을 명확히 알려 주세요.",
            }
            return {"status": CLARIFY, "reason": reason,
                    "message": messages.get(reason, "낮은 위험과 짧은 만기 중 어느 조건을 우선할까요?")}

        rows = read_catalog_scope(self.engine, product_ids=product_ids, product_type=product_type)
        return self.recommend_eligible(eligible_catalog_rows(rows, filters), priority, filters)

    def recommend_eligible(self, eligible, priority, filters):
        candidates = ranked_eligible_candidates(eligible, priority)
        context = {"priority": priority, "constraints": [asdict(item) for item in filters]}
        if not candidates:
            return {"status": "no_match", **context, "message": "조건에 맞는 확정 만기 상품을 찾지 못했어요."}
        if len(candidates) == 1:
            return {"status": "single_match", **context, "candidates": candidates,
                    "selected_id": candidates[0]["product_id"], "message": "조건에 맞는 상품이 한 개 있습니다."}
        return self.explain(candidates, priority, context)

    def route(self, question):
        filters = question_constraints(question)
        if filters == () and self.has_unconstrained_adapter:
            priority = read_priority(self.generate(priority_example(question), 24, unconstrained=True))
            if priority in (RISK, MATURITY):
                return priority, filters, None
            return CLARIFY, filters, "ambiguous_priority"
        raw = self.generate(intent_example(question), 112) if filters is not None else ""
        priority, reason = verify_intent(raw, filters)
        if filters and reason in ("unverified_intent", "unconfirmed_constraints"):
            raw = self.generate(clarified_filter_example(question, filters), 112)
            priority, reason = verify_intent(raw, filters)
        return priority, filters, reason

    def explain(self, candidates, priority, context):
        facts = facts_for(candidates, priority)
        if facts["risk_relation"] == facts["maturity_relation"] == "같음":
            return {"status": "tie", **context, "candidates": candidates,
                    "message": "두 상품의 위험등급과 확정 만기가 같습니다."}
        raw = self.generate(explanation_example(facts), 96)
        verified = check_explanation(raw, facts)
        return {
            "status": "ok",
            **context,
            **facts,
            "candidates": candidates,
            "explanation": verified or comparison_text(facts),
            "explanation_source": "verified_model" if verified else "catalog_template",
        }


def main():
    cli = parser(__doc__)
    cli.add_argument("--question", action="append", required=True, help="비교할 한국어 질문. 반복 지정 가능.")
    selection = cli.add_mutually_exclusive_group(required=True)
    selection.add_argument("--product-id", nargs=2, metavar=("ID1", "ID2"))
    selection.add_argument("--product-type", help="비교 후보를 찾을 상품 유형. 예시 채권형.")
    cli.add_argument("--db", type=Path, default=Path("instance/catalog.sqlite3"))
    cli.add_argument("--adapter", type=Path)
    cli.add_argument("--legacy", action="store_true", help="재현을 위해 이전 우선조건 전용 모델을 실행합니다.")
    args = cli.parse_args()
    config = read_config(args.config)
    experiment = "grounded" if args.legacy else "constrained"
    adapter = args.adapter or Path(config["training"]["output"]) / experiment / "checkpoint"
    if not (adapter / "adapter_model.safetensors").is_file():
        cli.error(f"LoRA 어댑터를 찾을 수 없습니다. {adapter}")
    engine = open_catalog(args.db)
    try:
        service = RecommendationService(engine, config["model"], adapter, structured=not args.legacy)
        for question in args.question:
            result = service.recommend(question, product_ids=args.product_id, product_type=args.product_type)
            print(json.dumps({"question": question, **result}, ensure_ascii=False))
    except ValueError as error:
        cli.error(str(error))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
