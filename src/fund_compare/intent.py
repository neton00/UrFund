"""Parse model intent and verify that explicit filters survive the model call."""

import json
import re
from dataclasses import dataclass

from .contrast import MATURITY, RISK

TERM = "maturity_months"
CLARIFY = "needs_clarification"
OPERATORS = ("eq", "lte", "gte")
INTENT_PROMPT = (
    "펀드 비교 질문을 구조화한다. 손실 위험이 낮은 쪽이 우선이면 risk_grade, 더 짧은 만기가 "
    "우선이면 maturity_type, 우선순위가 없거나 지원하지 않으면 needs_clarification이다. "
    "기간이나 등급의 필수 조건은 constraints에 모두 기록한다. 기간의 field는 maturity_months이고 "
    "1년은 12개월로 변환한다. 등급의 field는 risk_grade이고 등급 숫자를 그대로 사용한다. "
    "op는 정확히 eq, 이하·이내 lte, 이상 gte이며 value는 정수다. 감수할 수 있는 기간은 제약이 아니다. "
    "최장 만기·고위험 선호·환매·수익률·보수 같은 미지원 조건은 needs_clarification으로 표시한다. "
    'JSON 하나만 출력한다. 예: {"priority":"risk_grade","constraints":[{"field":"maturity_months","op":"eq","value":30}]}'
)

_NUMBER = r"(?:\d{1,3}|(?<![가-힣])(?:한|두|세|네))"
_WORD_VALUES = {"한": 1, "두": 2, "세": 3, "네": 4}
_MEASURES = re.compile(rf"(?P<value>{_NUMBER})\s*(?P<unit>개월|달|년|등급)")
_BEFORE = re.compile(r"(최대|최소|정확히|딱)\s*$")
_AFTER = re.compile(r"(?:\s*)(까지만|까지|이내|이하|이상|초과|미만|전후|짜리|만기|이고|인(?![가-힣])|로\s*맞|로\s*한정|만(?![기가]))")
_TOLERATED = re.compile(r"^\s*(?:쯤\s*)?(?:더\s*)?(?:묶여도|걸려도|늦어도|길어도|정도\s*걸려도|걸리는\s*건\s*괜찮)")
_OTHER_ATTRIBUTE = re.compile(
    r"환매|중도(?:에)?\s*(?:찾|회수|인출|해지)|가입\s*비용|수수료|총보수|운용\s*보수|"
    r"수익률|세후|세금|과세|원금\s*보장|배당"
)
_REVERSE = re.compile(
    r"고위험|더\s*공격적인|(?:만기|기간)[^.!?,\n]{0,26}(?:가장|제일|더)\s*(?:긴|늦은|늦게)|"
    r"(?:가장|제일|더)\s*늦게\s*만기|(?:만기|기간)(?:가|이)?\s*늦은\s*(?:쪽|후보|상품)"
)


@dataclass(frozen=True, order=True)
class Constraint:
    field: str
    op: str
    value: int

    def accepts(self, actual):
        if actual is None:
            return False
        if self.op == "lte":
            return actual <= self.value
        if self.op == "gte":
            return actual >= self.value
        return actual == self.value


def intent_example(question):
    return {"system_prompt": INTENT_PROMPT, "request": {"question": question}}


def clarified_filter_example(question, filters):
    operators = {"eq": "정확히", "lte": "최대", "gte": "최소"}
    labels = {TERM: ("만기", "개월"), RISK: ("위험등급", "등급")}
    stated = []
    for condition in filters:
        field, unit = labels[condition.field]
        stated.append(f"{field} {operators[condition.op]} {condition.value}{unit}")
    return intent_example(". ".join(stated) + " 조건이 필수입니다. " + question)


def read_intent(text):
    try:
        result = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(result, dict) or result.keys() != {"priority", "constraints"}:
        return None
    priority, values = result["priority"], result["constraints"]
    if priority not in (RISK, MATURITY, CLARIFY) or not isinstance(values, list) or len(values) > 4:
        return None
    constraints = []
    for value in values:
        if not isinstance(value, dict) or value.keys() != {"field", "op", "value"}:
            return None
        field, op, number = value["field"], value["op"], value["value"]
        if field not in (TERM, RISK) or op not in OPERATORS or type(number) is not int:
            return None
        if not 1 <= number <= (6 if field == RISK else 1200):
            return None
        constraints.append(Constraint(field, op, number))
    return priority, tuple(sorted(set(constraints)))


def question_constraints(question):
    """Return verified filters or None when the wording cannot be applied safely."""
    if _OTHER_ATTRIBUTE.search(question) or _REVERSE.search(question):
        return None
    constraints = set()
    for match in _MEASURES.finditer(question):
        left, right = question[:match.start()], question[match.end():]
        if _TOLERATED.match(right):
            continue
        before, after = _BEFORE.search(left), _AFTER.match(right)
        prefix, suffix = before[1] if before else "", after[1] if after else ""
        if suffix in ("전후", "미만", "초과") or not (prefix or suffix):
            return None
        lower = prefix == "최소" or suffix == "이상"
        upper = prefix == "최대" or suffix in ("까지", "까지만", "이내", "이하")
        if lower and upper:
            return None
        op = "gte" if lower else "lte" if upper else "eq"
        raw, unit = match.group("value", "unit")
        value = _WORD_VALUES[raw] if raw in _WORD_VALUES else int(raw)
        field = RISK if unit == "등급" else TERM
        if unit == "년":
            value *= 12
        if not 1 <= value <= (6 if field == RISK else 1200):
            return None
        constraints.add(Constraint(field, op, value))
    if len(constraints) > 4:
        return None
    return tuple(sorted(constraints))


def verify_intent(text, filters):
    if filters is None:
        return CLARIFY, "unsupported_condition"
    parsed = read_intent(text)
    if parsed is None:
        return CLARIFY, "unverified_intent"
    priority, model_filters = parsed
    if model_filters != filters:
        return CLARIFY, "unconfirmed_constraints"
    if priority == CLARIFY:
        return CLARIFY, "ambiguous_priority"
    return priority, None
