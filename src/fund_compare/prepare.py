"""Build reproducible comparison examples from the original AI Hub files."""

import json
import random
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from .common import FIELDS, parser, read_config, write_json, write_jsonl


def normalize(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).casefold()


def data_files(root, split, group):
    return sorted(
        path for path in root.rglob("*")
        if path.is_file() and path.suffix.strip() == ".json"
        and split in path.parts and group in path.parts
    )


def load_catalog(paths):
    products = defaultdict(set)
    for path in paths:
        raw = json.loads(path.read_bytes())
        products[normalize(raw["product_name"])].add(json.dumps(raw, ensure_ascii=False, sort_keys=True))
    catalog = {
        name: json.loads(next(iter(variants)))
        for name, variants in products.items()
        if len(variants) == 1
    }
    ambiguous = set(products) - set(catalog)
    return catalog, ambiguous


def evidence_fields(question, product):
    prioritized = sorted(
        FIELDS,
        key=lambda field: -sum(keyword in question for keyword in FIELDS[field][1]),
    )
    return {
        field: product[field]
        for field in [field for field in prioritized if product.get(field)][:2]
    }


def make_examples(paths, catalog, ambiguous, settings):
    groups = defaultdict(list)
    for name, product in catalog.items():
        groups[product["product_type"]].append(name)
    excluded = Counter()
    rows = []
    for path in paths:
        label = json.loads(path.read_bytes())
        names = label["product_names"]
        if not isinstance(names, list) or not names or not all(isinstance(name, str) for name in names):
            excluded["invalid_product_names"] += 1
            continue
        positives = list(dict.fromkeys(map(normalize, names)))
        if any(name in ambiguous for name in positives):
            excluded["ambiguous_product_name"] += 1
            continue
        if any(name not in catalog for name in positives):
            excluded["unmatched_product_name"] += 1
            continue

        rng = random.Random(f'{settings["seed"]}:{label["cot_id"]}')
        alternatives = sorted({
            name
            for positive in positives
            for name in groups[catalog[positive]["product_type"]]
        } - set(positives))
        if len(alternatives) < settings["alternative_count"]:
            excluded["insufficient_alternatives"] += 1
            continue
        selected = positives + rng.sample(alternatives, settings["alternative_count"])
        rng.shuffle(selected)
        candidates = []
        targets = []
        for index, name in enumerate(selected, start=1):
            product = catalog[name]
            product_id = f"P{index}"
            candidates.append({
                "product_id": product_id,
                "product_name": product["product_name"],
                "product_type": product["product_type"],
                "investment_strategy_excerpt": product.get("investment_strategy", "")[:160],
                **{field: product.get(field, "") for field in FIELDS},
            })
            if name in positives:
                evidence = evidence_fields(label["question"], product)
                details = ", ".join(f"{FIELDS[field][0]} {value}" for field, value in evidence.items())
                targets.append({
                    "product_id": product_id,
                    "evidence": evidence,
                    "explanation": (
                        f"{product_id}의 주요 비교 근거는 {details}입니다."
                        if details else f"{product_id}에서 확인 가능한 비교 근거가 없습니다."
                    ),
                })
        rows.append({
            "id": label["cot_id"],
            "question": label["question"],
            "candidates": candidates,
            "target": {"products": targets},
        })
    return rows, dict(excluded)


def main():
    args = parser(__doc__).parse_args()
    settings = read_config(args.config)["data"]
    source = Path(settings["source"])
    out = Path(settings["processed"])
    raw = data_files(source, "Training", "01.원천데이터")
    training = data_files(source, "Training", "02.라벨링데이터")
    final = data_files(source, "Validation", "02.라벨링데이터")
    if not (raw and training and final):
        raise SystemExit(f"원천데이터와 학습·검증 라벨 JSON을 {source}에서 확인하세요.")

    catalog, ambiguous = load_catalog(raw)
    training_rows, training_excluded = make_examples(training, catalog, ambiguous, settings)
    test_rows, test_excluded = make_examples(final, catalog, ambiguous, settings)
    if len(training_rows) < 2 or not test_rows:
        raise SystemExit("상품명이 연결된 학습·평가 데이터가 충분하지 않습니다.")
    if {row["id"] for row in training_rows} & {row["id"] for row in test_rows}:
        raise SystemExit("학습과 평가에 동일한 라벨 ID가 있습니다.")

    random.Random(settings["seed"]).shuffle(training_rows)
    cutoff = max(1, min(len(training_rows) - 1, round(len(training_rows) * settings["dev_fraction"])))
    splits = {"train": training_rows[cutoff:], "dev": training_rows[:cutoff], "test": test_rows}
    out.mkdir(parents=True, exist_ok=True)
    for name, rows in splits.items():
        write_jsonl(out / f"{name}.jsonl", rows)
    write_jsonl(out / "catalog.jsonl", catalog.values())
    summary = {
        "seed": settings["seed"],
        "raw_product_files": len(raw),
        "catalog_size": len(catalog),
        "ambiguous_product_names": len(ambiguous),
        "catalog_attribute_value_counts": {
            field: len({product.get(field, "") for product in catalog.values()}) for field in FIELDS
        },
        "labels": {"original_training": len(training), "original_validation": len(final)},
        "excluded": {"original_training": training_excluded, "original_validation": test_excluded},
        "split_sizes": {name: len(rows) for name, rows in splits.items()},
    }
    write_json(out / "data_summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
