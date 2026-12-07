"""Compare base and fine-tuned outputs using the same held-out cases."""

import json
from collections import Counter
from pathlib import Path

from .common import FIELDS, parser, read_config, read_jsonl, write_json, write_jsonl


def read_prediction(text):
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("products"), list):
        return None
    products = value["products"]
    if not all(
        isinstance(item, dict)
        and isinstance(item.get("product_id"), str)
        and isinstance(item.get("explanation"), str)
        and isinstance(item.get("evidence"), dict)
        and all(isinstance(field_value, str) for field_value in item["evidence"].values())
        for item in products
    ):
        return None
    ids = [item["product_id"] for item in products]
    return products if len(ids) == len(set(ids)) else None


def evidence_keys(products):
    return {(item["product_id"], field) for item in products for field in item["evidence"]}


def score(example, prediction):
    expected = example["target"]["products"]
    predicted = prediction or []
    catalog = {item["product_id"]: item for item in example["candidates"]}
    expected_ids = {item["product_id"] for item in expected}
    predicted_ids = {item["product_id"] for item in predicted}
    target_keys = evidence_keys(expected)
    supported = set()
    claim_count = 0
    for item in predicted:
        product = catalog.get(item["product_id"], {})
        for field, value in item["evidence"].items():
            claim_count += 1
            if field in FIELDS and value.strip() and value.strip() == product.get(field, "").strip():
                supported.add((item["product_id"], field))
    return {
        "examples": 1,
        "valid_json": int(prediction is not None),
        "true_positives": len(predicted_ids & expected_ids),
        "predicted_products": len(predicted_ids),
        "expected_products": len(expected_ids),
        "evidence_claims": claim_count,
        "unsupported_evidence_claims": claim_count - len(supported),
        "expected_evidence_fields": len(target_keys),
        "correct_expected_evidence_fields": len(target_keys & supported),
    }


def summarize(totals):
    return {
        **totals,
        "json_valid_rate": totals["valid_json"] / totals["examples"],
        "product_f1": 2 * totals["true_positives"] / (totals["predicted_products"] + totals["expected_products"]),
        "evidence_error_rate": (
            totals["unsupported_evidence_claims"] / totals["evidence_claims"] if totals["evidence_claims"] else None
        ),
        "evidence_field_recall": totals["correct_expected_evidence_fields"] / totals["expected_evidence_fields"]
        if totals["expected_evidence_fields"] else None,
    }


def run_eval(rows, config, adapter=None):
    from .modeling import generate, load_for_generation

    model, tokenizer, device = load_for_generation(config, adapter)
    totals = Counter()
    results = []
    for example in rows:
        text = generate(example, model, tokenizer, device, config["max_new_tokens"])
        prediction = read_prediction(text)
        scores = score(example, prediction)
        totals.update(scores)
        results.append({**example, "generation": text, "scores": scores})
    return summarize(totals), results


def main():
    cli = parser(__doc__)
    cli.add_argument("--limit", type=int, help="최종 평가에 사용할 최대 예시 수.")
    cli.add_argument("--base-only", action="store_true", help="학습 전 모델만 평가합니다.")
    cli.add_argument("--adapter", type=Path, help="비교할 LoRA 경로. 기본값은 설정의 checkpoint입니다.")
    args = cli.parse_args()
    if args.limit is not None and args.limit < 1:
        cli.error("--limit must be at least 1")
    if args.base_only and args.adapter:
        cli.error("--base-only cannot be combined with --adapter")
    config = read_config(args.config)
    output = Path(config["training"]["output"])
    adapter = args.adapter or output / "checkpoint"
    if not args.base_only and not adapter.is_dir():
        cli.error(f"LoRA 어댑터 폴더를 찾을 수 없습니다. {adapter}")
    rows = read_jsonl(Path(config["data"]["processed"]) / "test.jsonl")[:args.limit]
    if not rows:
        cli.error("평가 예시가 없습니다. prepare를 먼저 실행하세요.")
    destination = output / "evaluation"
    if args.base_only:
        destination /= "base_only"
    if args.limit is not None:
        destination /= f"sample_{args.limit}"
    destination.mkdir(parents=True, exist_ok=True)
    runs = {"base": None}
    if not args.base_only:
        runs["fine_tuned"] = adapter
    metrics = {"model": config["model"]["id"], "adapter": str(adapter) if not args.base_only else None, "runs": {}}
    for name, checkpoint in runs.items():
        print(f"{name} 평가 중 ({len(rows)}건)", flush=True)
        summary, results = run_eval(rows, config["model"], checkpoint)
        metrics["runs"][name] = summary
        write_jsonl(destination / f"{name}_predictions.jsonl", results)
    write_json(destination / "metrics.json", metrics)
    print(json.dumps(metrics, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
