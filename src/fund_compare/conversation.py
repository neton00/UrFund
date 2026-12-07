"""Guide a fund comparison across turns using catalog-backed criteria."""

import re
from dataclasses import asdict, dataclass, field, replace

from .catalog_db import FUND_TYPES, read_product_details
from .contrast import MATURITY, RISK
from .intent import TERM, Constraint, question_constraints
from .recommend import eligible_catalog_rows, read_comparison_rows, read_value
from .theme_search import explicit_themes

MAX_MESSAGE_LENGTH = 3000
_DIVIDEND = re.compile(r"배당\s*주|고배당|배당\s*펀드")
_RISK_GOAL = re.compile(r"안정|보수적|덜\s*위험|위험.{0,12}(?:낮|적|줄)|손실.{0,10}(?:낮|적|줄)|변동성.{0,8}(?:낮|적)")
_TERM_GOAL = re.compile(r"만기.{0,8}(?:짧|빠른|빠르|앞당)|짧은\s*(?:만기|기간)|빨리\s*(?:회수|끝)")
_PRIORITY_CONTEXT = re.compile(r"흔들|출렁|변동|공격적|손해|손실|위험|만기|회수|투자\s*기간")
_UNBOUNDED_TERM = re.compile(r"만기\s*(?:는\s*)?(?:제한\s*없|상관없)|기간\s*(?:은\s*)?(?:제한\s*없|상관없)|^(?:제한\s*)?없(?:어요|음)?[.!]?$")
_SCOPE_REQUEST = (
    r"(?:알려|보여|찾아|비교해|검색해|살펴봐|봐)"
    r"(?:\s*(?:줘(?:요)?|주세요|봐(?:요)?|볼래(?:요)?|보세요))?"
)
_ALL_TYPES_REQUEST = re.compile(
    r"(?<![가-힣])(?:전체|모든|전부)(?:\s*(?:상품(?:\s*유형)?|펀드|유형|종류|다))?"
    r"\s*(?:에서|로|를|을)?\s*(?:한\s*번|쭉|좀)?"
    rf"(?:\s*{_SCOPE_REQUEST})?[\s.!?~…]*$"
)
_UNRESTRICTED_TYPE = re.compile(
    r"(?:유형|종류)\s*(?:은|는|이|가|을|를)?\s*(?:딱히\s*)?"
    r"(?:상관\s*없(?:어요|습니다|어)?|가리지\s*말고|한정하지\s*말고)"
    rf"(?:\s*{_SCOPE_REQUEST})?[\s.!?~…]*$"
)
_ANY_TYPE_REPLY = re.compile(
    r"(?:아무\s*거나|다|어느\s*쪽이든)(?:\s*(?:괜찮(?:아(?:요)?|습니다)|상관\s*없(?:어요|습니다|어)?))?[\s.!?~…]*"
)
_HORIZON_REPLY = re.compile(
    r"(?:(?:투자\s*)?기간(?:은|이)?\s*|만기(?:는|가)?\s*)?(?:한\s*)?"
    r"(?P<duration>(?:\d{1,3}|한|두|세|네|다섯|여섯|일곱|여덟|아홉|열)\s*년(?:\s*\d{1,3}\s*(?:개월|달))?|"
    r"(?:\d{1,3}|한|두|세|네|다섯|여섯|일곱|여덟|아홉|열)\s*(?:개월|달))"
    r"\s*(?:정도(?:예요|요)?|쯤(?:이요|요)?|이라니(?:까|깐)(?:요)?|이요|이에요|예요|입니다|요|으로요?|"
    r"(?:까지는\s*)?묶어\s*둘\s*수\s*있(?:어요|습니다))?[\s.!?~…]*"
)
_HORIZON_NUMBER = re.compile(
    r"(?:한\s*)?(?P<value>[1-9]\d{0,2})\s*(?:정도(?:면|만)?|쯤(?:이면)?|이면|까지(?:만)?)?\s*"
    r"(?:괜찮(?:다|아(?:요)?|습니다|겠어요|을\s*것\s*같(?:아요|은데요))|가능(?:해요|합니다)|이요|요)?[\s.!?~…]*"
)
_HORIZON_UNIT = re.compile(r"(?P<unit>개월|달|년)\s*(?:이요|요|입니다|으로(?:요)?)?[\s.!?~…]*")
_DURATION_WORDS = dict(zip("한 두 세 네 다섯 여섯 일곱 여덟 아홉 열".split(), range(1, 11), strict=True))
_DURATION_PART = re.compile(r"(\d+|한|두|세|네|다섯|여섯|일곱|여덟|아홉|열)\s*(년|개월|달)")
_ABOUT = re.compile(r"(?:(?:넌|너(?:는|가)?|당신(?:은)?|UrFund(?:는)?)\s*)?(?:누구(?:야|예요|세요|인가요)?|무슨\s*서비스(?:야|예요)?)[\s.!?]*", re.IGNORECASE)
_DETAILS = re.compile(
    r"(?:(?:어떤\s*(?:상품|펀드)(?:이야|인가요|이에요|이죠)?)|"
    r"(?:(?:(?:이|그|추천한|방금\s*보여준)\s*)?(?:상품|펀드|투자\s*전략)(?:은|이|을)?\s*"
    r"(?:뭐(?:야|예요|죠)?|어떤\s*거야|설명해\s*(?:줘|주세요|줘요)|알려\s*(?:줘|주세요|줘요))))[\s.!?]*"
)
_ACCEPT_SCOPE = re.compile(r"그\s*기준으로|위험등급과\s*만기\s*기준으로")
_TYPE_NEGATION = re.compile(r"(?:제외|빼고|말고|싫|제치고)")
_CLEAR_THEME = re.compile(r"관심\s*(?:상품|주제)\s*제한\s*없|배당(?:주)?\s*조건\s*(?:제외|빼)")
_CONFIRM_THEME = re.compile(r"이\s*주제로\s*비교|이\s*주제로\s*찾아")
_UNVERIFIABLE_RETURN = re.compile(
    r"(?:연간?|월간?|수익(?:률| 목표)?)\s*\d+(?:\.\d+)?\s*(?:%|퍼센트)|"
    r"\d+(?:\.\d+)?\s*(?:%|퍼센트)\s*(?:이상|수익|보장)|원금.{0,5}손실.{0,5}(?:없|제로)"
)


@dataclass
class Conversation:
    priority: str | None = None
    product_type: str | None = None
    keyword: str | None = None
    suggested_keyword: str | None = None
    horizon_answered: bool = False
    scope_answered: bool = False
    pending: str | None = None
    filters: list[Constraint] = field(default_factory=list)
    last_product_ids: list[str] = field(default_factory=list)
    unconfirmed_horizon: int | None = None

    @classmethod
    def from_dict(cls, payload):
        filters = [Constraint(**item) for item in payload.get("filters", [])]
        return cls(**{**payload, "filters": filters})


_QUESTIONS = {
    "goal": (
        "손실 위험을 낮추는 것과 만기가 짧은 것 중 어느 쪽을 더 우선할까요?",
        "낮은 위험과 짧은 만기 중 어떤 기준이 더 중요한가요?",
    ),
    "horizon": (
        "비교할 상품의 최대 만기를 어느 정도로 볼까요? ‘5년’이나 ‘만기 제한 없음’처럼 답해 주세요.",
        "만기가 최대 몇 년 또는 몇 개월인 상품까지 볼까요?",
    ),
    "scope": (
        "비교할 상품 유형이 있나요? 유형을 정하지 않았다면 전체에서 찾아볼 수 있어요.",
        "어떤 상품 유형을 비교할까요? 특정 유형을 원하지 않으면 전체 유형에서 비교할게요.",
    ),
    "unsupported": (
        "해당 조건은 현재 카탈로그에서 확인하기 어려워요. 위험등급과 확정 만기 기준으로 비교할까요?",
        "요청한 조건을 검증할 수 없어요. 위험등급과 확정 만기로 비교를 계속할까요?",
    ),
    "theme": (
        "관심 있는 상품 주제를 한 가지 알려 주세요. 기준에 맞는 후보를 찾아볼게요.",
        "먼저 살펴볼 투자 대상이나 전략을 하나 골라 주세요.",
    ),
}


def _choose_question(model, topic, state):
    variants = _QUESTIONS[topic]
    example = {
        "system_prompt": (
            '펀드 비교 대화에서 아직 정하지 않은 기준을 묻는다. 요청의 질문 선택지 중 하나를 그대로 '
            '골라 {"question":"질문"} 형식의 JSON으로 답한다.'
        ),
        "request": {
            "pending": topic, "priority": state.priority, "product_type": state.product_type,
            "question_options": variants,
        },
    }
    generated = read_value(model.generate(example, 90), "question")
    return (generated, "verified_model") if generated in variants else (variants[0], "guided_template")


def _horizon_limit(message):
    match = _HORIZON_REPLY.fullmatch(message)
    if not match:
        return None
    duration = 0
    for amount, unit in _DURATION_PART.findall(match["duration"]):
        value = int(amount) if amount.isdecimal() else _DURATION_WORDS[amount]
        duration += value * (12 if unit == "년" else 1)
    return duration if 1 <= duration <= 1200 else None


def _read_preferences(model, state, message):
    if state.pending == "unsupported" and not _ACCEPT_SCOPE.search(message):
        return "unsupported"
    if _UNVERIFIABLE_RETURN.search(message):
        return "unsupported"
    if state.pending == "horizon":
        bare_number = _HORIZON_NUMBER.fullmatch(message)
        if bare_number:
            state.unconfirmed_horizon = int(bare_number["value"])
            return "horizon"
        unit_reply = _HORIZON_UNIT.fullmatch(message)
        if state.unconfirmed_horizon is not None and unit_reply:
            message = f'최대 {state.unconfirmed_horizon}{unit_reply["unit"]}'
    explicit = explicit_themes(message)
    if _CLEAR_THEME.search(message):
        state.keyword, state.suggested_keyword = None, None
    elif state.suggested_keyword and _CONFIRM_THEME.search(message):
        state.keyword, state.suggested_keyword = state.suggested_keyword, None
    elif len(explicit) == 1 and not _TYPE_NEGATION.search(message):
        state.keyword, state.suggested_keyword = next(iter(explicit)), None
    elif explicit:
        return "theme"
    types = [value for value in FUND_TYPES if value in message]
    negated = _TYPE_NEGATION.search(message)
    all_types = not types and (
        (_ALL_TYPES_REQUEST.search(message) and not negated)
        or _UNRESTRICTED_TYPE.search(message)
        or (state.pending == "scope" and _ANY_TYPE_REPLY.fullmatch(message))
    )
    if all_types:
        state.product_type, state.scope_answered = None, True
    elif len(types) == 1 and not negated:
        state.product_type, state.scope_answered = types[0], True
    elif types:
        return "scope"

    safe_message = _DIVIDEND.sub("상품", message)
    filters = question_constraints(safe_message)
    has_no_bound = bool(_UNBOUNDED_TERM.search(message))
    if filters is None and not has_no_bound:
        limit = _horizon_limit(message) if state.pending == "horizon" or state.horizon_answered else None
        if limit:
            filters = (Constraint(TERM, "lte", limit),)
        elif state.pending == "horizon" and not re.search(r"환매|보장|수수료|수익률|최장|(?:가장|제일)\s*긴", safe_message):
            return "horizon"
    if filters is None:
        return "unsupported"
    if has_no_bound:
        state.filters = [condition for condition in state.filters if condition.field != TERM]
        state.horizon_answered = True
        state.unconfirmed_horizon = None
    if filters:
        names = {condition.field for condition in filters}
        state.filters = [condition for condition in state.filters if condition.field not in names] + list(filters)
        if TERM in names:
            state.horizon_answered = True
            state.unconfirmed_horizon = None

    risk_goal, term_goal = _RISK_GOAL.search(message), _TERM_GOAL.search(message)
    if risk_goal and term_goal:
        priority, _, reason = model.route(safe_message)
        state.priority = priority if not reason else None
    elif risk_goal:
        state.priority = RISK
    elif term_goal:
        state.priority = MATURITY
    elif state.pending in (None, "goal") and not state.priority and _PRIORITY_CONTEXT.search(safe_message):
        priority, _, reason = model.route(safe_message)
        if not reason and priority in (RISK, MATURITY):
            state.priority = priority
    if (not explicit and not state.suggested_keyword and not state.keyword
            and state.pending in (None, "goal", "theme") and not _CLEAR_THEME.search(message)):
        inferred = model.suggest_search_theme(message)
        if inferred:
            state.suggested_keyword = inferred[0]
    return None


def _choices(topic, eligible, state):
    if topic == "goal":
        return ["위험이 낮은 쪽이 좋아요", "만기가 짧은 쪽이 좋아요"]
    if topic == "horizon":
        if state.unconfirmed_horizon is not None:
            value = state.unconfirmed_horizon
            return [f"{value}개월", f"{value}년"] if value <= 100 else [f"{value}개월"]
        return ["최대 24개월", "최대 36개월", "만기 제한 없음"]
    if topic == "scope":
        return ["전체 유형", *(kind for kind in FUND_TYPES if any(row[0]["product_type"] == kind for row in eligible))]
    if topic == "theme":
        return ["배당주", "국공채", "인덱스", "관심 상품 제한 없음"]
    if topic == "unsupported":
        return ["위험등급과 만기 기준으로 비교할게요"]
    if topic == "confirm_theme":
        return ["이 주제로 비교", "관심 상품 제한 없음"]
    if topic == "done":
        return ["어떤 상품이야?"]
    return []


def _describe_products(model, product_ids):
    items = read_product_details(model.engine, product_ids)
    descriptions = []
    for item in items:
        strategy = item["investment_strategy"].strip()
        sentence = (f'{item["product_name"]}\n{item["product_type"]} · {item["risk_grade_label"]} · '
                    f'카탈로그 만기 {item["maturity_type"]}')
        if strategy:
            sentence += f'\n카탈로그 투자전략 — {strategy}'
        descriptions.append(sentence)
    if any(item["source_dataset_id"] == 71938 for item in items):
        descriptions.append("자료 출처 — AI Hub 금융상품·서비스 및 소비자 특성 데이터")
    return "\n\n".join(descriptions)


def conversation_turn(model, state, message):
    message = message.strip()
    about = bool(_ABOUT.fullmatch(message))
    details = bool(_DETAILS.fullmatch(message))
    previous = replace(state)
    forced_question = None if about or details else _read_preferences(model, state, message)
    preview = state.suggested_keyword if not forced_question else None
    active_keyword = preview or state.keyword
    rows = read_comparison_rows(model.engine, product_type=state.product_type, keyword=active_keyword)
    assessed = eligible_catalog_rows(rows, state.filters)
    risk_floor = 4 if state.priority == RISK and not any(item.field == RISK for item in state.filters) else None
    eligible = [item for item in assessed if item[1] >= risk_floor] if risk_floor is not None else assessed
    criteria = {
        "priority": state.priority, "product_type": state.product_type, "keyword": active_keyword,
        "constraints": [asdict(condition) for condition in state.filters], "candidate_count": len(eligible),
        "scope_answered": state.scope_answered, "risk_floor": risk_floor,
    }
    if active_keyword:
        criteria["catalog_match_count"] = len(rows)
    if about:
        return {"status": "info", "criteria": criteria, "suggestions": _choices(state.pending, eligible, state),
                "message": "저는 UrFund예요. 펀드 카탈로그에서 조건에 맞는 상품을 찾고 위험등급, 만기, 투자전략을 비교해 드려요."}
    if details:
        description = _describe_products(model, state.last_product_ids) if state.last_product_ids else ""
        if description:
            return {"status": "info", "criteria": criteria, "message": description}
        next_topic = state.pending or "goal"
        prompt = _QUESTIONS[next_topic][0] if next_topic in _QUESTIONS else "비교하고 싶은 상품의 유형을 알려 주세요."
        return {"status": "info", "criteria": criteria, "suggestions": _choices(next_topic, eligible, state),
                "message": f"조건에 맞는 후보가 나오면 투자전략을 설명할 수 있어요. {prompt}"}
    if preview:
        state.last_product_ids = []
        state.pending = "confirm_theme"
        detected = f"카탈로그에서 관련 상품 {len(rows):,}건을 찾았어요." if rows else "현재 카탈로그에서 관련 상품을 찾지 못했어요."
        return {"status": "followup", "criteria": criteria, "followup_source": "catalog_search",
                "message": f"말씀하신 관심 주제를 ‘{preview}’로 이해했어요. {detected} 이 주제로 볼까요?",
                "suggestions": ["이 주제로 비교", "관심 상품 제한 없음"]}
    if forced_question:
        topic = forced_question
    elif not state.priority:
        topic = "goal"
    elif not state.horizon_answered or state.unconfirmed_horizon is not None:
        topic = "horizon"
    elif not state.scope_answered:
        topic = "scope"
    else:
        if state.pending == "done" and state == previous:
            return {"status": "info", "criteria": criteria, "suggestions": _choices(state.pending, eligible, state),
                    "message": "직전 후보의 투자전략을 볼까요? 조건을 바꾸려면 새 만기나 상품 유형을 알려 주세요."}
        result = model.recommend_eligible(eligible, state.priority, state.filters)
        if result["status"] != "no_match":
            state.pending = "done"
            state.last_product_ids = [item["catalog_id"] for item in result["candidates"]]
            if risk_floor is not None and max(item[1] for item in eligible) == risk_floor:
                result["message"] = "이 조건에서 가장 위험이 낮은 후보도 4등급(보통위험)이에요. " + result.get("message", "")
                result["message"] = result["message"].rstrip()
            return {**result, "criteria": criteria, "suggestions": _choices(state.pending, eligible, state)}
        state.last_product_ids = []
        if assessed and risk_floor is not None:
            lowest = max(assessed, key=lambda item: item[1])[0]["risk_grade_label"]
            result["message"] = (f"현재 범위에서 비교 가능한 확정 만기 상품은 {len(assessed):,}건이고, "
                                 f"위험이 가장 낮은 후보도 {lowest}이에요. "
                                 "손실 위험을 낮추려면 상품 유형을 넓히거나 최대 만기를 바꿔볼까요?")
        elif active_keyword and rows:
            result["message"] = (f"관련 상품은 {len(rows):,}건 있지만, 현재 조건으로 확정 만기를 비교할 수 있는 "
                                 "후보는 없어요.")
        state.pending = "scope" if state.product_type else "horizon"
        options = _choices(state.pending, eligible, state)
        if state.keyword:
            options.append("관심 상품 제한 없음")
        return {**result, "criteria": criteria, "suggestions": options}
    if state != previous and not forced_question:
        state.last_product_ids = []
    state.pending = topic
    options = _choices(topic, eligible, state)
    if topic == "horizon" and state.unconfirmed_horizon is not None:
        question = (f"최대 만기를 {options[0]}과 {options[1]} 중 어느 쪽으로 볼까요?" if len(options) == 2
                    else f"최대 만기가 {options[0]}인가요? 숫자와 단위를 함께 알려 주세요.")
        source = "guided_template"
    else:
        question, source = _choose_question(model, topic, state)
    return {"status": "followup", "message": question, "followup_source": source,
            "suggestions": options, "criteria": criteria}
