"""Build and evaluate search-theme supervision from local questions and paraphrases."""

import json
import random
import re
from collections import Counter
from pathlib import Path

from .common import parser, read_config, read_jsonl, write_json, write_jsonl
from .grounded_experiment import batch_generate
from .theme_search import THEMES, explicit_themes, read_theme, theme_example

HOLDOUT = {
    "배당주": ("기업들이 벌어들인 돈을 주주에게 나눠주는 종목을 모은 펀드가 궁금해요.",
            "주식에서 정기적으로 이익을 배분하는 기업 위주로 찾아 주세요."),
    "국공채": ("민간 기업보다 정부가 발행한 채권에 담는 상품을 보고 싶어요.",
            "시청이나 도청과 같은 지방정부가 돈을 조달할 때 발행하는 채권 중심으로 찾아요."),
    "회사채": ("정부 발행분 말고 민간 기업이 빚을 내려고 발행한 증권을 담고 싶어요.",
            "상장 기업들이 발행하고 이자를 주는 채권을 모은 상품은 뭐가 있나요?"),
    "단기금융": ("잠깐 남는 돈을 만기가 며칠이나 몇 달인 금융시장 상품으로 굴리는 펀드가 있나요?",
             "기업어음과 양도성예금증서처럼 만기가 매우 가까운 것에 담는 상품을 보고 싶어요."),
    "인덱스": ("운용사가 개별 종목을 고르기보다 증시 전체 지표와 비슷하게 움직이는 상품을 원해요.",
            "시장 전체의 움직임을 그대로 따라가도록 종목 비중을 맞추는 게 궁금해요."),
    "성장주": ("매출이 빠르게 늘고 앞으로 사업을 크게 키울 회사들에 투자하고 싶어요.",
            "지금 이익보다는 나중에 더 크게 성장할 회사들의 주식을 모은 펀드를 찾아요."),
    "가치주": ("실제 기업 가치에 비해 증시에서 싸게 거래되는 주식을 모은 상품이 있나요?",
            "재무가 괜찮은데도 시장이 제값을 주지 않는 기업에 투자하고 싶어요."),
    "해외주식": ("한국 증시 밖 여러 나라 거래소에 상장된 종목으로 투자 범위를 넓히고 싶어요.",
             "미국과 유럽 시장의 기업 지분에 담는 상품을 찾고 있습니다."),
    "반도체": ("컴퓨터 메모리와 AI용 칩을 설계하거나 만드는 기업들에 투자할 만한 펀드를 보고 싶어요.",
            "파운드리와 웨이퍼 생산 업체에 투자하는 쪽이 관심 있어요."),
    "헬스케어": ("신약을 개발하는 회사와 의료기기 업체를 담는 펀드가 있나요?",
             "병원이나 건강관리 기술에 투자하는 분야가 궁금해요."),
    "ESG": ("기후 대응과 노동 환경, 이사회 운영을 모두 고려하는 펀드를 찾아 주세요.",
            "이익뿐 아니라 환경 영향과 기업의 사회적 책임까지 심사하는 투자가 궁금합니다."),
    "리츠": ("상업용 건물에서 임대료를 얻는 상장 신탁에 담는 펀드를 찾아요.",
           "오피스나 물류센터의 임대 수입을 얻는 부동산 신탁 쪽에 투자하고 싶어요."),
    None: (
        "안정적으로 수익을 얻고 싶어요.", "현금 100만 원으로 3년 정도 투자할래요.",
        "가장 수익률이 높은 상품이 궁금해요.", "위험을 낮추고 싶고 만기는 2년 정도예요.",
        "통장에 넣어 두면 어떤 게 제일 괜찮을까요?", "손실을 적게 보고 싶어요. 기간은 유연해요.",
        "상품 분류는 잘 모르겠고 세금이나 수수료의 차이가 궁금해요.", "중도 환매가 편한 펀드를 원해요.",
    ),
}

_FORMATS = (
    "{phrase} 관련 펀드를 비교해 주세요.",
    "두 후보 중 {phrase} 쪽 상품을 먼저 보고 싶어요.",
    "관심 있는 건 {phrase}예요. 해당하는 펀드가 있나요?",
    "변동성보다 투자 주제가 중요해요. {phrase} 관련 펀드를 찾아요.",
    "만기는 36개월을 생각해요. {phrase} 관련 상품부터 검토하고 싶어요.",
    "{phrase}에 관심이 있어요. 후보를 볼 수 있나요?",
)

_GENERAL = (
    "만기가 짧은 펀드가 궁금해요.", "위험등급을 낮춰 보고 싶어요.", "내 조건에 맞는 걸 알아서 골라 주세요.",
    "얼마나 손해를 볼 수 있을지 궁금해요.", "기간이 길어도 괜찮아요.", "퇴직 후를 위해 투자할래요.",
    "가장 높은 이자를 받으려면 어떻게 해요?", "만기 제한 없이 오래 투자할래요.",
    "상품을 사려면 얼마나 필요한가요?", "수익이 보장되는 걸 찾아요.",
    "수수료가 낮고 돈을 빨리 돌려받고 싶어요.", "1년 안에 자금을 써야 해요.",
    "3년 동안 돈을 굴릴 예정이에요.", "차이가 있다면 알려 주세요.",
    "매달 적립할 수 있는 펀드가 궁금해요.", "안전한 곳에 넣어 두고 싶습니다.",
    "높은 변동성은 감수하고 싶지 않아요.", "투자 비용을 적게 내고 싶습니다.",
)


def labeled(question, theme, phrase, row_id):
    return {**theme_example(question), "id": row_id, "target": {"theme": theme, "phrase": phrase}}


def requested_paraphrases(model_settings):
    from .modeling import load_for_generation

    model = load_for_generation(model_settings)
    jobs = []
    for label, theme in THEMES.items():
        for register in ("일상에서 말하는 짧은 구절", "뜻을 풀어 쓴 구절", "투자 대상의 예를 든 구절"):
            jobs.append((label, {
                "system_prompt": (
                    "금융 분야의 뜻을 고객이 말하는 한국어 핵심 구절 하나로 바꿔 쓴다. "
                    "실제 상품명, 수익률, 안전성 주장, 권유 문장을 쓰지 않는다. "
                    "투자 대상을 가리키는 명사구 하나만 한 줄로 적는다. "
                    "예를 들어 기업이 발행하는 채무증권의 뜻이면 ‘회사가 자금 조달을 위해 발행한 채권’이라고 쓴다."
                ),
                "request": {"meaning": theme.meaning, "register": register},
            }))
    responses = batch_generate([example for _, example in jobs], model, 12, 48)
    for (label, _), answer in zip(jobs, responses, strict=True):
        if not answer.strip():
            continue
        phrase = answer.strip().splitlines()[0].strip(' -"“”‘’`.:')
        phrase = re.split(r"(?:에|을|를)?\s*투자(?:하면|해\s*보세요|합니다|한다|하기)", phrase, maxsplit=1)[0].strip()
        if not 5 <= len(phrase) <= 45 or not re.search(r"[가-힣]", phrase):
            continue
        if re.search(r"[?{}\u3400-\u9fff]|보장|안전하|수익성|돈을 벌|해\s*보세요|습니다$|입니다$", phrase):
            continue
        if explicit_themes(phrase):
            continue
        for template in (_FORMATS[0], _FORMATS[2], _FORMATS[4]):
            yield template.format(phrase=phrase), label, phrase


def prepare(directory, settings, seed, generate_local):
    rng = random.Random(seed)
    train = []
    dev = []
    held_out = {q for group in HOLDOUT.values() for q in group}
    observed = Counter()
    counts = Counter()
    seen = set(held_out)

    def append(target_rows, source, question, theme, phrase):
        question = question.strip()
        if question in seen:
            return
        seen.add(question)
        target_rows.append(labeled(question, theme, phrase, f"{source}-{len(target_rows):04d}"))
        counts[source] += 1

    candidates = read_jsonl(directory / "train.jsonl")
    rng.shuffle(candidates)
    for row in candidates:
        question = row["question"]
        mentioned = explicit_themes(question)
        if len(mentioned) != 1:
            continue
        theme, phrase = next(iter(mentioned.items()))
        if observed[theme] < 12:
            append(train, "catalog_questions", question, theme, phrase)
            observed[theme] += 1

    for theme, entry in THEMES.items():
        meaning = re.sub(r"(?:에 투자|해 투자|를 추종| 추종|에 노출)$", "", entry.meaning)
        meaning = f"{meaning} 투자" if "투자" not in meaning else meaning
        for phrase in (meaning, *entry.terms[:3]):
            for template in _FORMATS:
                append(train, "controlled", template.format(phrase=phrase), theme, phrase)
        question = f"제가 원하는 투자 방식은 {entry.meaning}입니다. 그런 펀드가 있나요?"
        append(dev, "validation", question, theme, entry.meaning)

    for question in _GENERAL:
        for template in ("{q}", "처음 알아보고 있어요. {q}", "상담받고 싶습니다. {q}"):
            append(train, "no_theme", template.format(q=question), None, None)
    for question in ("투자할 만한 게 있을까요?", "어떤 걸 먼저 보면 좋겠어요?", "요즘 괜찮은 상품을 알고 싶어요."):
        append(dev, "validation", question, None, None)

    if generate_local:
        for question, theme, phrase in requested_paraphrases(settings):
            append(train, "local_paraphrases", question, theme, phrase)
    rng.shuffle(train)
    write_jsonl(directory / "theme_train.jsonl", train)
    write_jsonl(directory / "theme_dev.jsonl", dev)
    summary = {"training_rows": len(train), "dev_rows": len(dev), "sources": dict(counts),
               "catalog_training_rows_by_theme": dict(observed)}
    write_json(directory / "theme_summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False))


def evaluate(config, checkpoint, destination):
    from .modeling import load_for_generation

    cases = [(question, target) for target, questions in HOLDOUT.items() for question in questions]
    examples = [theme_example(question) for question, _ in cases]
    predictions = {"keyword": []}
    for question, _ in cases:
        matches = explicit_themes(question)
        predictions["keyword"].append(next(iter(matches)) if len(matches) == 1 else None)
    details = [{"question": question, "expected": expected} for question, expected in cases]
    for label, adapter in (("base", None), ("lora", checkpoint)):
        model = load_for_generation(config, adapter)
        answers = batch_generate(examples, model, 16, 96)
        extracted = [read_theme(answer, question) for (question, _), answer in zip(cases, answers, strict=True)]
        predictions[label] = [match[0] if match else None for match in extracted]
        for row, match in zip(details, extracted, strict=True):
            row[label + "_evidence"] = match[1] if match else None
        del model

    metrics = {}
    for label, values in predictions.items():
        counts = Counter()
        for (question, expected), predicted, row in zip(cases, values, details, strict=True):
            counts["questions"] += 1
            counts["correct"] += predicted == expected
            counts["theme_questions"] += expected is not None
            counts["correct_theme"] += expected is not None and predicted == expected
            counts["false_themes_on_generic_questions"] += expected is None and predicted is not None
            row[label] = predicted
        metrics[label] = dict(counts)
    destination.mkdir(parents=True, exist_ok=True)
    write_json(destination / "metrics.json", metrics)
    write_jsonl(destination / "predictions.jsonl", details)
    print(json.dumps(metrics, ensure_ascii=False, indent=2))


def main():
    cli = parser(__doc__)
    cli.add_argument("--prepare", action="store_true")
    cli.add_argument("--local-paraphrases", action="store_true", help="Generate extra questions with local Qwen.")
    args = cli.parse_args()
    config = read_config(args.config)
    processed = Path(config["data"]["processed"])
    output = Path(config["training"]["output"]) / "catalog_search"
    if args.prepare:
        prepare(processed, config["model"], config["data"]["seed"], args.local_paraphrases)
        return
    training = {row["request"]["question"] for row in read_jsonl(processed / "theme_train.jsonl")}
    if training & {question for questions in HOLDOUT.values() for question in questions}:
        raise ValueError("Theme benchmark overlaps with training questions.")
    evaluate(config["model"], output / "checkpoint", output / "evaluation")


if __name__ == "__main__":
    main()
