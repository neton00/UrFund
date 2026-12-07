"""Create paired financial questions using catalog facts."""

import random
import re
from collections import defaultdict
from itertools import combinations
from pathlib import Path

from .common import FIELDS, parser, read_config, read_jsonl, write_json, write_jsonl
from .prepare import normalize

RISK = "risk_grade"
MATURITY = "maturity_type"

TRAIN_QUESTIONS = {
    RISK: (
        "두 상품 중 위험등급이 가리키는 손실 위험이 낮은 쪽을 우선하고 싶어요. 만기가 더 길어도 괜찮아요.",
        "만기 차이는 감수할 수 있어요. 위험이 적은 쪽을 골라 위험등급과 만기를 비교해 주세요.",
        "시간은 충분해요. 위험등급을 기준으로 덜 위험한 상품을 먼저 고르고 두 상품의 만기도 짚어 주세요.",
        "기간이 길어지는 건 괜찮지만 위험은 낮추고 싶어요. 어떤 상품이 이 조건에 더 잘 맞는지 설명해 주세요.",
    ),
    MATURITY: (
        "두 상품 중 만기가 더 짧은 쪽을 우선하고 싶어요. 위험등급상 위험이 더 높아도 괜찮아요.",
        "투자 위험은 더 감수할 수 있어요. 만기가 짧은 쪽을 골라 위험등급과 만기를 비교해 주세요.",
        "위험등급의 차이보다 만기가 중요해요. 먼저 만기에 도달하는 쪽과 그 상품의 위험을 알려 주세요.",
        "위험을 어느 정도 더 감수하더라도 장기로 가져가기 어려워요. 만기가 짧은 쪽과 그 이유를 비교해 주세요.",
    ),
}
TEST_QUESTIONS = {
    RISK: (
        "자금을 오래 묶어둘 여유가 있어요. 둘 중 손실 위험이 더 낮은 후보부터 살펴보고 싶어요. 그 선택의 절충점도 알려주세요.",
        "기다리는 기간보다 위험을 낮추는 게 중요합니다. 어떤 후보를 먼저 검토하면 되는지와 그 선택으로 감수할 점을 알려주세요.",
    ),
    MATURITY: (
        "변동성이 다소 높아도 감수할게요. 두 후보 중 투자 기간이 더 짧게 잡힌 쪽을 검토하고 싶어요. 그 선택의 절충점도 알려주세요.",
        "위험이 조금 높아지는 건 괜찮습니다. 돈이 묶이는 기간을 줄이려면 둘 중 어디부터 볼지, 그 이유와 감수할 점을 알려주세요.",
    ),
}


def months(value):
    match = re.fullmatch(r"(?:최초설정일(?:로)?부터\s*)?(?:(\d+)년)?\s*(?:(\d+)개월)?", value.strip())
    if match and any(match.groups()):
        return 12 * int(match[1] or 0) + int(match[2] or 0)
    return None


def grade(value):
    return int(value.split("등급", 1)[0])


def comparison_candidates(catalog):
    groups = defaultdict(list)
    for product in catalog:
        term = months(product[MATURITY])
        if term:
            key = tuple(product[field] for field in ("product_type", "tax_type", "protected_type", "liquidity_conditions"))
            groups[key].append((grade(product[RISK]), term, product))
    by_type = defaultdict(list)
    for key, items in sorted(groups.items()):
        for (grade_a, term_a, first), (grade_b, term_b, second) in combinations(items, 2):
            if (grade_a - grade_b) * (term_a - term_b) > 0:
                by_type[key[0]].append((first, second))
    return by_type


def select_pairs(catalog, count, rng):
    by_type = comparison_candidates(catalog)
    for pairs in by_type.values():
        rng.shuffle(pairs)
    selected = []
    seen = set()
    seen_products = set()
    # Use distinct products where possible, with balanced coverage across available types.
    for require_new_products in (True, False):
        remaining = {kind: iter(pairs) for kind, pairs in sorted(by_type.items())}
        while remaining and len(selected) < count:
            for kind, iterator in list(remaining.items()):
                for pair in iterator:
                    names = frozenset(product["product_name"] for product in pair)
                    if names in seen or (require_new_products and names & seen_products):
                        continue
                    selected.append(pair)
                    seen.add(names)
                    seen_products.update(names)
                    break
                else:
                    del remaining[kind]
                if len(selected) == count:
                    break
    if len(selected) != count:
        raise ValueError(f"Found {len(selected)} qualifying pairs, expected {count}.")
    return selected


def rule_answer(candidates, priority):
    if priority == RISK:
        chosen = max(candidates, key=lambda product: grade(product[RISK]))
    elif priority == MATURITY:
        chosen = min(candidates, key=lambda product: months(product[MATURITY]))
    else:
        raise ValueError(f"Unknown priority: {priority}")
    other = next(candidate for candidate in candidates if candidate is not chosen)
    short_reason, tradeoff = (
        ("위험이 더 낮고", "대신 만기가 더 깁니다.")
        if priority == RISK else ("만기가 더 짧고", "대신 위험등급상 위험은 더 높습니다.")
    )
    evidence = {field: chosen[field] for field in (RISK, MATURITY)}
    explanation = (
        f'{chosen["product_id"]}의 위험등급은 {chosen[RISK]}, 만기는 {chosen[MATURITY]}입니다. '
        f'{other["product_id"]}({other[RISK]}, 만기 {other[MATURITY]})보다 {short_reason} '
        f'질문의 우선 조건에 맞습니다. {tradeoff}'
    )
    return {"products": [{"product_id": chosen["product_id"], "evidence": evidence, "explanation": explanation}]}


def make_rows(pairs, split, rng):
    questions = TRAIN_QUESTIONS if split == "train" else TEST_QUESTIONS
    rows = []
    for number, pair in enumerate(pairs):
        candidates = []
        for index, product in enumerate(rng.sample(pair, 2), start=1):
            candidates.append({
                "product_id": f"P{index}",
                "product_name": product["product_name"],
                "product_type": product["product_type"],
                "investment_strategy_excerpt": product["investment_strategy"][:160],
                **{field: product[field] for field in FIELDS},
            })
        pair_id = f"contrast-{split}-{number + 1:03}"
        for priority, templates in questions.items():
            for variant, question in enumerate(templates) if split == "test" else [(0, rng.choice(templates))]:
                rows.append({
                    "id": f"{pair_id}-{priority}-{variant}",
                    "pair_id": pair_id,
                    "priority": priority,
                    "variant": variant,
                    "question": question,
                    "candidates": candidates,
                    "target": rule_answer(candidates, priority),
                })
    return rows


def candidate_names(rows):
    return {normalize(item["product_name"]) for row in rows for item in row["candidates"]}


def write_balanced_training(directory, seed):
    """Increase paired supervision without increasing the number of training rows."""
    destination = directory / "contrast"
    rows = read_jsonl(destination / "train.jsonl")
    original = [row for row in rows if "pair_id" not in row]
    pairs = defaultdict(list)
    for row in rows:
        if "pair_id" in row:
            pairs[row["pair_id"]].append(row)
    if not pairs or any(len(pair) != 2 or {row["priority"] for row in pair} != {RISK, MATURITY}
                        for pair in pairs.values()):
        raise ValueError("Expected complete risk/maturity training pairs.")

    rng = random.Random(seed)
    pair_pool = list(pairs.values())
    pairs_to_draw = max(len(pair_pool), (len(rows) + 2) // 4)
    repeat_count, remainder = divmod(pairs_to_draw, len(pair_pool))
    sampled_pairs = pair_pool * repeat_count + rng.sample(pair_pool, remainder)
    paired_rows = [
        {**row, "id": f'{row["id"]}-balanced-{index}'}
        for index, pair in enumerate(sampled_pairs)
        for row in pair
    ]
    combined = rng.sample(original, len(rows) - len(paired_rows)) + paired_rows
    rng.shuffle(combined)
    write_jsonl(destination / "train_balanced.jsonl", combined)
    summary = {
        "seed": seed,
        "training_rows": len(combined),
        "original_rows": len(combined) - len(paired_rows),
        "paired_rows": len(paired_rows),
        "unique_training_pairs": len(pairs),
    }
    write_json(destination / "balanced_summary.json", summary)
    return summary


def main():
    cli = parser(__doc__)
    cli.add_argument("--balanced-only", action="store_true",
                     help="Build a balanced training split from the existing contrast training split.")
    args = cli.parse_args()
    config = read_config(args.config)
    directory = Path(config["data"]["processed"])
    if args.balanced_only:
        print(write_balanced_training(directory, config["data"]["seed"]))
        return
    rng = random.Random(config["data"]["seed"])
    catalog = read_jsonl(directory / "catalog.jsonl")
    training = read_jsonl(directory / "train.jsonl")
    seen_training = candidate_names(training)
    seen = seen_training | candidate_names(read_jsonl(directory / "dev.jsonl")) | candidate_names(read_jsonl(directory / "test.jsonl"))
    train_pool = [item for item in catalog if normalize(item["product_name"]) in seen_training]
    test_pool = [item for item in catalog if normalize(item["product_name"]) not in seen]
    train_pairs = select_pairs(train_pool, config["contrast"]["train_pairs"], rng)
    test_pairs = select_pairs(test_pool, config["contrast"]["test_pairs"], rng)
    augmented_rows = make_rows(train_pairs, "train", rng)
    test_rows = make_rows(test_pairs, "test", rng)
    if len(augmented_rows) >= len(training):
        raise ValueError("Paired replacements must be smaller than the original training split.")
    if seen & candidate_names(test_rows):
        raise ValueError("A held-out contrast product occurs in the original data splits.")
    replaced = rng.sample(range(len(training)), len(augmented_rows))
    combined = training.copy()
    for index, row in zip(replaced, augmented_rows, strict=True):
        combined[index] = row
    output = directory / "contrast"
    output.mkdir(parents=True, exist_ok=True)
    write_jsonl(output / "train.jsonl", combined)
    write_jsonl(output / "test.jsonl", test_rows)
    summary = {
        "seed": config["data"]["seed"],
        "training_size_each": len(training),
        "replacement_training_rows": len(augmented_rows),
        "training_pairs": len(train_pairs),
        "test_pairs": len(test_pairs),
        "test_rows_including_paraphrases": len(test_rows),
        "unique_test_products": len(candidate_names(test_rows)),
        "overlap_with_existing_splits": len(seen & candidate_names(test_rows)),
    }
    write_json(output / "data_summary.json", summary)
    print(summary)


if __name__ == "__main__":
    main()
