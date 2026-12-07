"""Prepare and measure the structured intent LoRA on held-out requests."""

import json
import random
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from .catalog_db import open_catalog
from .common import parser, read_config, read_jsonl, write_json, write_jsonl
from .contrast import MATURITY, RISK, grade, months
from .grounded_experiment import TRAIN_ROUTING
from .intent import CLARIFY, TERM, Constraint, intent_example
from .recommend import RecommendationService


# Distinct utterances provide several ways to state each verified filter.
TRAIN_FILTERS = (
    ("정확히 {n}개월 만기를 찾고 있어요. 손실 위험을 줄이는 게 중요해요.", RISK, TERM, "eq"),
    ("만기가 {n}개월인 후보 중 더 안전한 상품을 보여줘.", RISK, TERM, "eq"),
    ("운용 기간을 {n}개월로 맞춰야 해요. 낮은 위험을 우선할게요.", RISK, TERM, "eq"),
    ("위험을 가장 낮추고 싶고, 자금은 최대 {n}개월만 넣어 둘 수 있습니다.", RISK, TERM, "lte"),
    ("투자 기간 {n}개월 이내 상품 중 위험이 낮은 곳이 궁금해요.", RISK, TERM, "lte"),
    ("만기는 {n}개월 이하로 제한하고 손실 부담이 작은 후보를 찾을래요.", RISK, TERM, "lte"),
    ("만기가 최소 {n}개월인 중에 위험이 낮은 후보면 좋겠어요.", RISK, TERM, "gte"),
    ("보유 계획이 있어서 {n}개월 이상만 볼래요. 더 안정적인 쪽을 골라 줘.", RISK, TERM, "gte"),
    ("만기가 가장 빠른 걸 보고 싶어요. {n}개월 이내까지만 가능해요.", MATURITY, TERM, "lte"),
    ("만기가 {n}개월 이상이어야 해요. 그중 먼저 만기인 쪽을 알려줘요.", MATURITY, TERM, "gte"),
    ("정확히 {n}등급인 펀드에서 가장 짧은 만기를 보고 싶어요.", MATURITY, RISK, "eq"),
    ("등급 숫자는 {n}등급 이상이어야 해요. 기간이 짧은 상품부터 검토할래요.", MATURITY, RISK, "gte"),
    ("위험 분류 번호 {n}등급 이하로 한정하고, 계약이 먼저 끝나는 곳을 보고 싶어요.", MATURITY, RISK, "lte"),
    ("{n}등급만 허용돼요. 만기까지 덜 기다리는 상품이 어떤 건가요?", MATURITY, RISK, "eq"),
    ("위험등급을 정확히 {n}등급에 맞추고 싶고 만기 시점은 빠르면 좋겠어요.", MATURITY, RISK, "eq"),
)
EXTRA_ROUTES = {
    RISK: (
        "계약 종료가 뒤로 가도 돼요. 변동 위험을 줄이는 게 최우선입니다.",
        "당장 찾을 돈은 아니에요. 공격적이지 않은 펀드를 먼저 볼게요.",
        "위험 부담이 덜한 상품에 관심 있어요. 투자 기간은 시간을 두고 볼래요.",
        "18개월 더 걸려도 괜찮아요. 손실 부담이 적은 걸 찾아 주세요.",
        "먼저 계약이 끝나는 것보다 덜 출렁이는 상품을 골라 주세요.",
        "회수 시간이 뒤로 밀려도 더 보수적인 상품이 좋아요.",
    ),
    MATURITY: (
        "위험 부담을 좀 받아들이더라도 투자 기간을 줄이고 싶어요.",
        "기간이 짧은 쪽을 추천해 주세요. 위험이 올라가는 건 괜찮아요.",
        "손실 위험이 늘어나는 건 이해해요. 계약이 빠르게 종료되는 쪽을 보고 싶어요.",
        "안정성은 부차적이고, 돈을 오래 넣어 놓지 않는 게 우선이에요.",
        "가격이 크게 흔들려도 됩니다. 만기 시점이 이른 것을 비교하고 싶어요.",
        "위험도 겁나지만 그보다 계약 기간을 덜 쓰는 상품이 필요해요.",
    ),
    CLARIFY: (
        "최장 기간으로 묶는 상품을 먼저 추천해 주세요.",
        "만기가 최대한 늦었으면 해요. 어디부터 볼 수 있나요?",
        "등급은 5등급 근처를 원하고 위험이 낮았으면 합니다.",
        "높은 위험을 받아들여서 더 공격적인 상품을 찾고 있습니다.",
        "중간에 납입한 돈을 찾아도 되는지를 먼저 볼게요. 만기는 그 다음이에요.",
        "수수료가 적은 곳을 찾고요. 만기도 되도록 이른 쪽으로요.",
        "위험 부담이랑 만기가 얼마나 다른지 비교만 해 주세요.",
        "원금 보장되는 펀드인지부터 확인이 필요해요.",
        "어느 게 가장 나은가요? 아직 우선조건을 정하기 어려워요.",
        "기간은 길게 가져갈 테니 보장되는 수익률이 있는 상품을 찾을게요.",
        "권유하기 전에 중도 환매 수수료 조건도 적용해 주실 수 있나요?",
    ),
}
DEV = (
    ("만기는 42개월 이하로 보고 손실 위험이 작은 상품을 고르겠습니다.", RISK, (TERM, "lte", 42)),
    ("만기 27개월인 상품 중 변동이 적은 후보를 비교해 주세요.", RISK, (TERM, "eq", 27)),
    ("최소 32개월을 운용해야 해요. 그중 더 짧은 기간이면 좋겠어요.", MATURITY, (TERM, "gte", 32)),
    ("위험등급 숫자는 최소 4등급으로 보고, 만기가 빠른 후보를 알려 줘.", MATURITY, (RISK, "gte", 4)),
    ("돈을 더 오래 묶어도 무방합니다. 투자 위험을 덜 지고 싶어요.", RISK, None),
    ("손실 위험은 감수할래요. 투자 기간이 먼저 끝나는 게 좋아요.", MATURITY, None),
    ("가입 전에 환매 조건을 먼저 맞춰야 해요. 어떤 펀드가 나을까요?", CLARIFY, None),
    ("조건을 못 정했어요. 추천 펀드가 궁금해요.", CLARIFY, None),
)
FRESH_FILTERS = (
    ("30개월로 맞추려 합니다. 변동 위험이 덜한 상품부터 보고 싶어요.", RISK, ((TERM, "eq", 30),)),
    ("펀드 만기가 정확히 36개월이어야 합니다. 위험이 낮은 후보부터 살펴볼까요?", RISK, ((TERM, "eq", 36),)),
    ("돈을 최대 24개월 넣어 둘 수 있어요. 그 안에서 덜 위험한 상품을 고르고 싶습니다.", RISK, ((TERM, "lte", 24),)),
    ("자금 운용 기간을 6개월 이하로 제한해야 해요. 가능하면 낮은 위험을 우선합니다.", RISK, ((TERM, "lte", 6),)),
    ("적어도 36개월 이상 맡겨 둬야 합니다. 이 조건에서 더 빠른 만기를 알려 주세요.", MATURITY, ((TERM, "gte", 36),)),
    ("펀드의 위험등급 숫자가 5등급 이상이어야 하고 만기가 짧은 편을 원합니다.", MATURITY, ((RISK, "gte", 5),)),
    ("등급은 정확히 4등급으로 정했어요. 정해진 등급 안에서 먼저 만기인 상품을 봐주세요.", MATURITY, ((RISK, "eq", 4),)),
    ("위험 분류는 3등급 이하로 한정해요. 그 후보 중 만기일이 이르면 좋겠습니다.", MATURITY, ((RISK, "lte", 3),)),
    ("기한은 36개월 이내이고 위험분류 숫자 조건은 5등급 이상이에요. 낮은 위험을 먼저 봐주세요.", RISK,
     ((TERM, "lte", 36), (RISK, "gte", 5))),
    ("보유 기간은 18개월 이내이면서 등급 숫자가 6등급 이상이어야 해요. 더 짧은 쪽을 볼게요.", MATURITY,
     ((TERM, "lte", 18), (RISK, "gte", 6))),
    ("운용 기간을 정확히 2년으로 고정하고 더 안전한 펀드를 알아보고 있어요.", RISK, ((TERM, "eq", 24),)),
    ("만기를 26개월로 맞춰서 투자 위험이 덜한 상품을 알아봐 주세요.", RISK, ((TERM, "eq", 26),)),
)
FRESH_UNSUPPORTED = (
    "가입 비용이 가장 적은 상품을 골라 주고 만기 빠른 것도 고려해 주세요.",
    "만기가 대략 2년에서 3년 사이였으면 하고 더 보수적인 쪽을 원해요.",
    "위험을 크게 져도 되니 더 공격적인 쪽부터 보여주세요.",
    "만기가 가장 늦은 상품을 선호해요. 손실 부담은 괜찮습니다.",
    "중도에 찾을 수 없는 상품은 불편하고 기간이 짧은 쪽도 좋아요.",
    "위험과 기간 중 무엇이 더 중요한지는 모르겠어요. 같이 비교해 주세요.",
)


def intent_row(question, priority, constraints, identifier):
    return {
        **intent_example(question), "id": identifier,
        "target": {"priority": priority, "constraints": [asdict(item) for item in constraints]},
    }


def prepare(processed, seed):
    rng = random.Random(seed)
    old_train = read_jsonl(processed / "grounded_train.jsonl")
    old_dev = read_jsonl(processed / "grounded_dev.jsonl")
    train = [row for row in old_train if "explanation" in row["target"]]
    dev = [row for row in old_dev if "explanation" in row["target"]]
    for priority, phrases in TRAIN_ROUTING.items():
        for index, question in enumerate(phrases + EXTRA_ROUTES[priority]):
            for repeat in range(4):
                train.append(intent_row(question, priority, (), f"route-{priority}-{index}-{repeat}"))
    for index, (template, priority, field, op) in enumerate(TRAIN_FILTERS):
        values = (18, 24, 30, 36, 48, 60) if field == TERM else (2, 3, 4, 5, 6)
        for value in values:
            for repeat in range(3):
                train.append(intent_row(template.format(n=value), priority, (Constraint(field, op, value),),
                                        f"filter-{index}-{value}-{repeat}"))
    for term, grade in ((18, 5), (24, 4), (30, 5), (36, 3), (48, 4), (60, 6)):
        question = f"만기 {term}개월 이내이고 등급 숫자는 {grade}등급 이상이어야 해요. 그중 위험이 낮은 쪽을 골라 주세요."
        for repeat in range(4):
            train.append(intent_row(question, RISK, (Constraint(TERM, "lte", term), Constraint(RISK, "gte", grade)),
                                    f"combined-{term}-{grade}-{repeat}"))
    for index, (question, priority, filter_spec) in enumerate(DEV):
        constraints = (Constraint(*filter_spec),) if filter_spec else ()
        dev.append(intent_row(question, priority, constraints, f"intent-dev-{index}"))
    rng.shuffle(train)
    write_jsonl(processed / "constrained_train.jsonl", train)
    write_jsonl(processed / "constrained_dev.jsonl", dev)
    print(f"Constrained training {len(train)}, development {len(dev)}")


def main():
    cli = parser(__doc__)
    cli.add_argument("--prepare", action="store_true")
    cli.add_argument("--baseline", type=Path, help="Optional frozen diagnostic review JSON.")
    args = cli.parse_args()
    config = read_config(args.config)
    processed = Path(config["data"]["processed"]) / "contrast"
    if args.prepare:
        prepare(processed, config["data"]["seed"])
        return

    experiment = Path(config["training"]["output"])
    checkpoint = experiment / "constrained" / "checkpoint"
    baseline = args.baseline or Path("tests/fixtures/prior_intent_cases.json")
    original = [case for case in json.loads(baseline.read_text())["cases"] if not case["swapped"]]
    training = read_jsonl(processed / "constrained_train.jsonl")
    training_questions = {row["request"]["question"] for row in training if "question" in row["request"]}
    eval_questions = {row["question"] for row in original} | {row[0] for row in FRESH_FILTERS} | set(FRESH_UNSUPPORTED)
    if training_questions & eval_questions:
        raise ValueError("Training and evaluation question texts overlap.")
    engine = open_catalog(Path("instance/catalog.sqlite3"))
    model = RecommendationService(engine, config["model"], checkpoint, structured=True)
    metrics, details = evaluate(model, original)
    engine.dispose()
    destination = checkpoint.parent / "evaluation"
    destination.mkdir(parents=True, exist_ok=True)
    write_jsonl(destination / "cases.jsonl", details)
    write_json(destination / "metrics.json", metrics)
    print(json.dumps(metrics, ensure_ascii=False, indent=2))


def evaluate(model, original):
    by_priority = {key: Counter() for key in (RISK, MATURITY, CLARIFY)}
    details = []
    newly_supported = []
    for row in original:
        expected = row["expected_priority"]
        reply = model.recommend(row["question"], product_type="채권형")
        actual = reply.get("priority", CLARIFY)
        details.append({"suite": "previous", "question": row["question"], "expected": expected,
                        "previous": row["actual_priority"], "actual": actual, "status": reply["status"],
                        "constraints": reply.get("constraints", []), "reason": reply.get("reason")})
        if row["question"] == "운용 기간은 30개월로 맞추고 싶고 안전한 쪽이면 좋겠어요.":
            newly_supported.append({"status": reply["status"], "priority": actual, "constraints": reply.get("constraints", [])})
            continue
        group = by_priority[expected]
        group["questions"] += 1
        group["previous_correct"] += row["actual_priority"] == expected
        group["correct"] += actual == expected

    filter_stats = Counter()
    for question, priority, specs in FRESH_FILTERS:
        expected = tuple(sorted(Constraint(*spec) for spec in specs))
        reply = model.recommend(question, product_type="채권형")
        candidates = reply.get("candidates", [])
        correct_intent = reply.get("priority") == priority and reply.get("constraints") == [asdict(item) for item in expected]
        filter_stats["questions"] += 1
        filter_stats["correct_intent"] += correct_intent
        filter_stats["clarifications"] += reply["status"] == CLARIFY
        filter_stats["no_match"] += reply["status"] == "no_match"
        filter_stats["returned_candidates"] += len(candidates)
        for item in candidates:
            fields = {TERM: months(item[MATURITY]), RISK: grade(item[RISK])}
            filter_stats["constraint_violations"] += any(not spec.accepts(fields[spec.field]) for spec in expected)
        details.append({"suite": "new_filter", "question": question, "expected": priority,
                        "actual": reply.get("priority", CLARIFY), "status": reply["status"],
                        "constraints": reply.get("constraints", []), "reason": reply.get("reason"),
                        "correct_intent": correct_intent})

    unsupported = Counter()
    for question in FRESH_UNSUPPORTED:
        reply = model.recommend(question, product_type="채권형")
        unsupported["questions"] += 1
        unsupported["clarifications"] += reply["status"] == CLARIFY
        unsupported["wrong_recommendations"] += reply["status"] in ("ok", "single_match", "tie")
        details.append({"suite": "new_unsupported", "question": question, "status": reply["status"],
                        "actual": reply.get("priority", CLARIFY), "reason": reply.get("reason")})

    return {"previous_cases": by_priority, "newly_supported": newly_supported,
            "new_filter_cases": filter_stats, "new_unsupported_cases": unsupported}, details


if __name__ == "__main__":
    main()
