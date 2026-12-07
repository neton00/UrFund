"""Normalize catalog search themes and validate model-extracted evidence."""

import json
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Theme:
    terms: tuple[str, ...]
    meaning: str


# A small catalog vocabulary provides labels. Questions and paraphrases supply the surface forms.
THEMES = {
    "배당주": Theme(("배당주", "배당 주식", "고배당"), "기업이 주주에게 이익을 배분하는 주식에 투자"),
    "국공채": Theme(("국공채", "국채", "국고채", "지방채"), "정부나 지방자치단체가 발행한 채권에 투자"),
    "회사채": Theme(("회사채", "기업채"), "기업이 발행한 채권에 투자"),
    "단기금융": Theme(("단기금융", "단기 금융", "MMF", "머니마켓"), "단기 금융시장 상품에 투자"),
    "인덱스": Theme(("인덱스", "지수추종", "지수 추종", "패시브"), "특정 시장지수의 움직임을 추종"),
    "성장주": Theme(("성장주", "성장 주식", "성장기업"), "사업과 매출이 성장하는 기업의 주식에 투자"),
    "가치주": Theme(("가치주", "가치 주식", "저평가"), "시장에서 내재 가치보다 저평가된 주식에 투자"),
    "해외주식": Theme(("해외주식", "해외 주식", "글로벌주식", "글로벌 주식", "미국주식", "미국 주식"), "한국 이외 국가의 주식에 투자"),
    "반도체": Theme(("반도체", "메모리칩"), "메모리와 시스템 칩 등 반도체 산업에 투자"),
    "헬스케어": Theme(("헬스케어", "헬스 케어", "바이오", "제약"), "건강 의료 제약과 바이오 산업에 투자"),
    "ESG": Theme(("ESG", "책임투자", "지속가능투자"), "환경과 사회적 책임, 지배구조를 고려해 투자"),
    "리츠": Theme(("리츠", "REITs", "부동산투자신탁"), "상장 부동산투자신탁을 통해 부동산 가치와 임대 수입에 노출"),
}

THEME_PROMPT = (
    "사용자가 찾는 펀드의 주된 투자 대상이나 투자 방식을 하나 추출한다. 요청에 있는 검색 주제 중 하나만 고른다. "
    "위험도, 만기, 희망 수익률, 금액만 있으면 주제가 없다. 주제가 여럿 있거나 모호하면 주제가 없다고 답한다. "
    "주제가 있으면 표현은 질문에 실제로 쓰인 핵심 구절을 그대로 복사한다. 상품 이름과 추천 결과는 쓰지 않는다. "
    'JSON 하나만 반환한다. 예시는 {"theme":"국공채","phrase":"정부가 발행한 채권"}, '
    '주제가 없으면 {"theme":null,"phrase":null}이다.'
)


def theme_example(question):
    return {
        "system_prompt": THEME_PROMPT,
        "request": {"question": question, "search_themes": {key: item.meaning for key, item in THEMES.items()}},
    }


def explicit_themes(question):
    found = {}
    for label, theme in THEMES.items():
        pattern = "|".join(re.escape(term) for term in sorted(theme.terms, key=len, reverse=True))
        match = re.search(pattern, question, re.IGNORECASE)
        if match:
            found[label] = match.group()
    if "배당주" not in found:
        match = re.search(r"배당\s*(?:주|펀드)", question)
        if match:
            found["배당주"] = match.group()
    return found


def read_theme(text, question):
    try:
        record = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(record, dict) or record.keys() != {"theme", "phrase"}:
        return None
    label, phrase = record["theme"], record["phrase"]
    if not isinstance(label, str) or label not in THEMES or not isinstance(phrase, str):
        return None
    phrase = phrase.strip()
    if not 2 <= len(phrase) <= 50 or phrase not in question:
        return None
    if phrase in {"낮은 위험", "안정적", "투자", "펀드", "상품", "수익", "추천", "위험", "만기",
                  "채권형", "주식형", "채권", "주식", "재간접", "파생형", "퇴직연금"}:
        return None
    return label, phrase
