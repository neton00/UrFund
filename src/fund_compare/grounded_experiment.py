"""Prepare and evaluate LoRA for question routing and grounded fund explanations."""

import json
import random
from collections import Counter, defaultdict
from pathlib import Path

from .catalog_db import catalog_product_id, open_catalog
from .common import parser, read_config, read_jsonl, write_json, write_jsonl
from .contrast import MATURITY, RISK, TRAIN_QUESTIONS
from .recommend import (
    CLARIFY, catalog_candidates, check_explanation, comparison_text, explanation_example, facts_for,
    priority_example, read_priority, read_value, requires_clarification,
)

TRAIN_ROUTING = {
    RISK: (
        "기간은 상관없고 손실 가능성을 낮추는 게 목적이에요.",
        "기다릴 수 있어요. 두 후보 중 상대적으로 안전한 쪽을 알려주세요.",
        "투자 기간이 길어지더라도 위험등급을 먼저 보고 싶어요.",
        "덜 출렁이는 쪽을 고르고 싶어요. 계약 기간은 중요하지 않아요.",
        "위험을 줄이기 위해 만기에서 양보할 수 있어요.",
        "자금이 묶이는 기간보다 안정성이 더 중요해요.",
        "손해 부담이 적은 후보부터 확인하고 싶어요.",
        "덜 위험한 상품 하나만 골라 주세요.",
        "시간이 오래 걸려도 손실 위험을 더 줄일 수 있는 선택은 무엇인가요?",
        "만기가 빨라도 위험이 크면 피하고 싶어요. 어떤 상품을 먼저 볼까요?",
        "가급적 변동이 작을 쪽을 먼저 골라 주실래요?",
        "중요한 건 상대적으로 낮은 투자 위험이고, 만기는 그 다음이에요.",
    ),
    MATURITY: (
        "위험 차이는 수용할 수 있어요. 빨리 만기가 오는 쪽을 찾아 주세요.",
        "더 일찍 투자 기간을 끝낼 수 있는 후보가 궁금합니다.",
        "얼마나 오래 돈이 묶이는지가 우선이에요. 짧은 쪽을 추천해 주세요.",
        "다른 계획이 있어서 계약이 먼저 끝나는 상품이 필요해요.",
        "위험은 조금 올라가도 되니 만기까지 덜 기다리는 쪽이 좋아요.",
        "투자 기간이 더 짧은 상품 하나를 고르고 싶어요.",
        "오래 맡겨 둘 수가 없어서 만기가 빠른 후보가 중요해요.",
        "손해 가능성보다 자금을 운용하는 기간이 짧은지가 중요해요.",
        "만기가 늦으면 안정적이어도 어려워요. 더 일찍 만기인 상품을 골라 주세요.",
        "두 상품 중 자금 회수 시점이 가까운 쪽을 먼저 볼래요.",
        "이 비교에서는 계약 기간이 짧은 쪽을 제일 먼저 볼게요.",
        "감수하더라도 투자금을 오래 묶고 싶지 않아요.",
    ),
    CLARIFY: (
        "둘 중 어떤 펀드가 더 좋아요?",
        "만기와 위험등급을 같이 설명해 주세요.",
        "위험도 중요하고 만기도 똑같이 중요해요.",
        "금리나 수익률이 더 높은 상품을 골라주세요.",
        "수수료가 가장 저렴한 곳이 좋아요.",
        "만기는 반드시 2년 이하여야 해요.",
        "위험등급이 4등급인 상품만 볼래요.",
        "과세 방식과 환매 수수료를 보고 싶어요.",
        "만기가 가장 긴 상품을 원합니다.",
        "손실 위험이 가장 높은 쪽을 볼래요.",
        "아직 무엇을 중요하게 볼지 결정하지 않았어요.",
        "손실 위험을 낮추고 싶은데, 만기는 6개월 이하가 필수예요.",
        "이번 달 은행 적금 금리를 알려 주세요.",
        "위험보다 만기, 만기보다 위험. 어느 게 나을까요?",
        "위험이 낮고 만기도 짧았으면 좋겠어요.",
        "조건 상관없으니 하나 골라줘.",
    ),
}

DEV_ROUTING = {
    RISK: ("기간은 여유롭습니다. 안전성이 상대적으로 나은 쪽을 보고 싶어요.",
           "만기를 조금 미뤄도 되니 위험 부담이 적은 쪽을 택할게요."),
    MATURITY: ("수익이 출렁여도 괜찮습니다. 계약이 더 먼저 끝나는 걸 골라 주세요.",
               "자금을 길게 운용할 여유가 없어서 기간이 덜 긴 쪽부터 볼래요."),
    CLARIFY: ("1년 만기에 중도 인출이 가능한 게 필요해요.",
              "위험 부담과 투자 기간 둘 다 살펴보고 싶어요."),
}

STRESS_ROUTING = {
    RISK: (
        "좀 오래 기다리더라도 손해 볼 가능성이 상대적으로 작은 걸 보여줘.",
        "빨리 끝나는 게 우선은 아니에요. 지금은 투자 위험부터 줄이고 싶어요.",
        "잠깐 묶이는 돈은 신경 안 써요. 두 가지 중 안정성 좋은 거 하나만요.",
        "만기가 짧다는 이유만으로 고르고 싶진 않아요. 덜 위험한 쪽으로 알려 주세요.",
        "회수 일정은 바꿔도 돼요. 위험등급상 부담이 적은 후보를 먼저 추천해 주세요.",
        "오래 들고 있더라도 가격 움직임이 작은 쪽이 낫겠어요.",
    ),
    MATURITY: (
        "다소 출렁여도 괜찮으니 돈을 더 일찍 되돌려 받을 수 있는 후보를 알려줘요.",
        "투자 위험은 우선순위가 아니에요. 만기가 가까운 쪽을 보고 싶어요.",
        "계약 끝나는 날짜가 이른 걸 골라줘. 더 위험해도 그건 감수할게.",
        "오래 가는 펀드는 안정적이어도 힘들어요. 일정이 짧은 걸로 부탁해요.",
        "위험등급은 두 번째고, 제일 중요한 건 운용 기간을 줄이는 거예요.",
        "장기간 묶어 두기는 곤란해요. 빨리 만기가 도래하는 후보를 먼저 추천해 주세요.",
    ),
    CLARIFY: (
        "기간이나 가격이 출렁이는 정도 둘 다 신경 쓰이는데 추천해 줄래요?",
        "투자 수익이 세후에 더 많이 남는 쪽은 어디야?",
        "최대 18개월까지만 자금을 묶어 둘 수 있어요.",
        "길게 가져갈 거라 만기까지 가장 긴 상품을 골라줘.",
        "위험등급 3등급 이내이고 만기가 1년인 상품을 골라줘요.",
        "요즘 금리 전망이 어떻게 될까?",
    ),
}

BOUNDARY_ROUTING = {
    RISK: (
        "두 해를 더 잡아도 돼요. 손실 가능성이 작은 쪽을 찾고 있어요.",
        "2년 더 길어도 상관없으니 위험 부담이 적은 상품을 골라 주세요.",
        "만기가 긴 상품은 피하고 싶은 게 아니라, 손실 위험부터 줄이고 싶어요.",
    ),
    MATURITY: (
        "변동이 커도 만기가 짧은 쪽을 우선해 주세요.",
        "기간이 가장 긴 상품은 불편해서요. 두 후보에서 만기가 짧은 쪽을 알려주세요.",
        "위험도 신경 쓰이지만 투자금을 덜 오래 묶는 쪽으로 골라 주세요.",
    ),
    CLARIFY: (
        "만기가 더 늦은 후보를 골라 주세요.",
        "투자 기간이 제일 긴 상품을 추천해 주세요.",
        "최소 24개월인 상품으로 골라 주세요.",
        "3년 이하 조건을 꼭 지켜 주세요.",
        "딱 5등급만 골라 주세요.",
        "한 달 이내로 만기가 오는 후보가 있을까요?",
    ),
}


def routing_rows(questions, prefix):
    return [
        {**priority_example(question), "id": f"{prefix}-{priority}-{index}", "target": {"priority": priority}}
        for priority, examples in questions.items()
        for index, question in enumerate(examples)
    ]


def training_rows(source, seed):
    train_questions = {key: phrases + TRAIN_QUESTIONS.get(key, ()) for key, phrases in TRAIN_ROUTING.items()}
    routes = routing_rows(train_questions, "route-train")
    development = routing_rows(DEV_ROUTING, "route-dev")
    rng = random.Random(seed)
    paired = [row for row in source if "pair_id" in row]
    pair_ids = sorted({row["pair_id"] for row in paired})
    if len(pair_ids) < 2:
        raise ValueError("Expected at least two contrast training pairs.")
    held_ids = set(rng.sample(pair_ids, min(len(pair_ids) - 1, 12)))
    train = [{**row, "id": f'{row["id"]}-{repeat}'} for repeat in range(6) for row in routes]
    for row in paired:
        candidates = row["candidates"]
        first, second = candidates
        swapped = [{**first, MATURITY: second[MATURITY]}, {**second, MATURITY: first[MATURITY]}]
        bucket = development if row["pair_id"] in held_ids else train
        for label, pair in (("tradeoff", candidates), ("aligned", swapped)):
            facts = facts_for(pair, row["priority"])
            target = comparison_text(facts)
            bucket.append({
                **explanation_example(facts), "id": f'{row["id"]}-write-{label}',
                "target": {"explanation": target},
            })
    rng.shuffle(train)
    return train, development


def batch_generate(examples, model_bundle, batch_size, tokens):
    from .modeling import generate_batch

    model, tokenizer, device = model_bundle
    return [
        answer for start in range(0, len(examples), batch_size)
        for answer in generate_batch(examples[start:start + batch_size], model, tokenizer, device, tokens)
    ]


def attach_catalog(rows, engine):
    candidates_by_pair = {}
    attached = []
    for row in rows:
        pair = row["pair_id"]
        if pair not in candidates_by_pair:
            ids = [catalog_product_id(item["product_name"]) for item in row["candidates"]]
            candidates = catalog_candidates(engine, product_ids=ids)
            for old, current in zip(row["candidates"], candidates, strict=True):
                if any(old[field] != current[field] for field in ("product_id", RISK, MATURITY)):
                    raise ValueError(f"Catalog facts differ from the evaluation labels for {pair}.")
            candidates_by_pair[pair] = candidates
        attached.append({**row, "candidates": candidates_by_pair[pair]})
    return attached


def evaluate(model_bundle, test_rows, batch_size):
    stress = routing_rows(STRESS_ROUTING, "stress")
    boundary = routing_rows(BOUNDARY_ROUTING, "boundary")
    routes = [priority_example(row["question"]) for row in test_rows] + stress + boundary
    route_answers = batch_generate(routes, model_bundle, batch_size, 24)
    model_priorities = [read_priority(text) for text in route_answers]
    scope_checks = [requires_clarification(row["request"]["question"]) for row in routes]
    predicted_routes = [
        CLARIFY if blocked else priority for blocked, priority in zip(scope_checks, model_priorities, strict=True)
    ]
    known_routes = predicted_routes[:len(test_rows)]
    routed = [
        facts_for(row["candidates"], priority) if priority in (RISK, MATURITY) else None
        for row, priority in zip(test_rows, known_routes, strict=True)
    ]
    facts_to_write = [fact for fact in routed if fact is not None]
    explanations = iter(batch_generate([explanation_example(fact) for fact in facts_to_write], model_bundle, batch_size, 96))
    counts = Counter()
    pairs = defaultdict(dict)
    results = []
    for row, priority, facts in zip(test_rows, known_routes, routed, strict=True):
        expected_id = row["target"]["products"][0]["product_id"]
        raw = next(explanations) if facts is not None else None
        verified = check_explanation(raw, facts) if raw is not None else None
        selected_id = facts["selected_id"] if facts is not None else None
        correct = priority == row["priority"] and selected_id == expected_id
        counts["questions"] += 1
        counts["correct_priority"] += priority == row["priority"]
        counts["correct_product"] += selected_id == expected_id
        counts["generated_explanations"] += raw is not None
        counts["json_valid_explanations"] += raw is not None and read_value(raw, "explanation") is not None
        counts["verified_explanations"] += verified is not None
        counts["fallback_explanations"] += raw is not None and verified is None
        counts["correct_and_verified"] += correct and verified is not None
        pairs[row["pair_id"]][row["priority"], row["variant"]] = (correct, correct and verified is not None)
        results.append({
            "id": row["id"], "expected_priority": row["priority"], "priority": priority,
            "expected_id": expected_id, "selected_id": selected_id, "facts": facts,
            "raw_explanation": raw, "verified_explanation": verified,
        })

    diagnostics = {"stress": defaultdict(Counter), "boundary": defaultdict(Counter)}
    checks = zip(stress + boundary, predicted_routes[len(test_rows):], model_priorities[len(test_rows):],
                 scope_checks[len(test_rows):], strict=True)
    for row, priority, raw_priority, scoped in checks:
        expected = row["target"]["priority"]
        group = row["id"].split("-", 1)[0]
        summary = diagnostics[group][expected]
        summary["questions"] += 1
        summary["correct"] += priority == expected
        summary["model_correct"] += raw_priority == expected
        summary["scope_checks"] += scoped
        results.append({
            "id": row["id"], "expected_priority": expected, "priority": priority,
            "model_priority": raw_priority, "scope_check": scoped,
        })

    return {
        **counts,
        "explanation_json_valid_rate": (
            counts["json_valid_explanations"] / counts["generated_explanations"]
            if counts["generated_explanations"] else None
        ),
        "explanation_fact_match_rate_given_valid_json": (
            counts["verified_explanations"] / counts["json_valid_explanations"]
            if counts["json_valid_explanations"] else None
        ),
        "unique_contrast_questions": len({row["question"] for row in test_rows}),
        "pairs": len(pairs),
        "pairs_correct_with_fallback": sum(scores[RISK, 0][0] and scores[MATURITY, 0][0] for scores in pairs.values()),
        "pairs_correct_with_verified_generation": sum(
            scores[RISK, 0][1] and scores[MATURITY, 0][1] for scores in pairs.values()
        ),
        "pairs_with_paraphrases_and_verified_generation": sum(
            all(verified for _, verified in scores.values()) for scores in pairs.values()
        ),
        "stress_routing": diagnostics["stress"],
        "boundary_routing": diagnostics["boundary"],
    }, results


def main():
    cli = parser(__doc__)
    cli.add_argument("--prepare", action="store_true", help="Write training and development examples.")
    cli.add_argument("--adapter", type=Path, help="Default is the grounded checkpoint.")
    cli.add_argument("--db", type=Path, default=Path("instance/catalog.sqlite3"))
    cli.add_argument("--batch-size", type=int, default=24)
    args = cli.parse_args()
    if args.batch_size < 1:
        cli.error("Batch size must be positive.")
    config = read_config(args.config)
    processed = Path(config["data"]["processed"]) / "contrast"
    experiment = Path(config["training"]["output"]) / "grounded"
    if args.prepare:
        train, development = training_rows(read_jsonl(processed / "train.jsonl"), config["data"]["seed"])
        write_jsonl(processed / "grounded_train.jsonl", train)
        write_jsonl(processed / "grounded_dev.jsonl", development)
        print(f"Grounded training {len(train)}, development {len(development)}")
        return

    from .modeling import load_for_generation

    adapter = args.adapter or experiment / "checkpoint"
    if not (adapter / "adapter_model.safetensors").is_file():
        cli.error(f"LoRA adapter not found: {adapter}")
    engine = open_catalog(args.db)
    try:
        rows = attach_catalog(read_jsonl(processed / "test.jsonl"), engine)
    finally:
        engine.dispose()
    destination = adapter.parent / "evaluation"
    destination.mkdir(parents=True, exist_ok=True)
    metrics = {}
    for label, checkpoint in (("base", None), ("grounded_lora", adapter)):
        print(f"Evaluating {label}", flush=True)
        model_bundle = load_for_generation(config["model"], checkpoint)
        metrics[label], results = evaluate(model_bundle, rows, args.batch_size)
        write_jsonl(destination / f"{label}.jsonl", results)
        del model_bundle
        write_json(destination / "metrics.json", metrics)
    print(json.dumps(metrics, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
