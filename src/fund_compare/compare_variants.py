"""Evaluate the base Qwen model, two LoRA variants, and the structured rule baseline."""

import json
from collections import Counter, defaultdict
from pathlib import Path

from .common import parser, read_config, read_jsonl, write_json, write_jsonl
from .contrast import MATURITY, RISK, rule_answer
from .evaluate import read_prediction, score, summarize


def evaluate_rows(rows, responses):
    totals = Counter()
    results = []
    for row, response in zip(rows, responses, strict=True):
        prediction = read_prediction(response)
        scores = score(row, prediction)
        totals.update(scores)
        results.append({**row, "generation": response, "scores": scores})
    return summarize(totals), results


def fully_correct(row):
    scores = row["scores"]
    return (
        scores["valid_json"] == 1
        and scores["predicted_products"] == scores["expected_products"] == scores["true_positives"]
        and scores["unsupported_evidence_claims"] == 0
        and scores["correct_expected_evidence_fields"] == scores["expected_evidence_fields"]
    )


def paired_metrics(results):
    by_pair = defaultdict(dict)
    for row in results:
        by_pair[row["pair_id"]][row["priority"], row["variant"]] = fully_correct(row)
    canonical = sum(
        outcomes[(RISK, 0)] and outcomes[(MATURITY, 0)] for outcomes in by_pair.values()
    )
    robust = sum(all(outcomes.values()) for outcomes in by_pair.values())
    return {
        "pairs": len(by_pair),
        "fully_correct_rows": sum(fully_correct(row) for row in results),
        "paired_success_count": canonical,
        "paired_success_rate": canonical / len(by_pair),
        "paired_success_with_paraphrases_count": robust,
        "paired_success_with_paraphrases_rate": robust / len(by_pair),
    }


def selection_metrics(results):
    summaries = {priority: Counter() for priority in (RISK, MATURITY)}
    correct_first = defaultdict(dict)
    for row in results:
        priority = row["priority"]
        prediction = read_prediction(row["generation"])
        expected = row["target"]["products"][0]["product_id"]
        first_matches = bool(prediction and prediction[0]["product_id"] == expected)
        correct_first[row["pair_id"]][priority, row["variant"]] = first_matches
        if row["variant"] == 0:
            stats = summaries[priority]
            stats["questions"] += 1
            stats["valid_json"] += prediction is not None
            stats["exactly_one_product"] += prediction is not None and len(prediction) == 1
            stats["first_product_correct"] += first_matches
            stats["fully_correct"] += fully_correct(row)
    return {
        "canonical_by_priority": summaries,
        "first_product_correct_in_both_questions": sum(
            values[RISK, 0] and values[MATURITY, 0] for values in correct_first.values()
        ),
    }


def responses_for(rows, model, tokenizer, device, settings, batch_size):
    from .modeling import generate_batch

    for first in range(0, len(rows), batch_size):
        yield from generate_batch(
            rows[first:first + batch_size], model, tokenizer, device, settings["max_new_tokens"]
        )
        finished = min(first + batch_size, len(rows))
        if finished == len(rows) or finished % (4 * batch_size) == 0:
            print(f"  {finished}/{len(rows)} generated", flush=True)


def main():
    cli = parser(__doc__)
    cli.add_argument("--batch-size", type=int, default=8)
    cli.add_argument("--rules-only", action="store_true")
    cli.add_argument("--adapter", type=Path, help="Evaluate a single additional adapter in its own results directory.")
    cli.add_argument("--limit", type=int, help="Use this many standard questions and complete contrast pairs for a small check.")
    args = cli.parse_args()
    if args.batch_size < 1 or (args.limit is not None and args.limit < 1):
        cli.error("Batch size and limit must be positive.")
    if args.adapter and args.rules_only:
        cli.error("--adapter cannot be combined with --rules-only")
    config = read_config(args.config)
    settings = config["model"]
    directory = Path(config["data"]["processed"])
    experiment = Path(config["training"]["output"])
    destination = args.adapter.parent / "comparison" if args.adapter else experiment / "comparison"
    if args.adapter and destination.resolve() == (experiment / "comparison").resolve():
        cli.error("Place the additional adapter inside a dedicated experiment directory.")
    standard = read_jsonl(directory / "test.jsonl")[:args.limit]
    contrast = read_jsonl(directory / "contrast" / "test.jsonl")
    if args.limit is not None:
        pairs = list(dict.fromkeys(row["pair_id"] for row in contrast))[:args.limit]
        contrast = [row for row in contrast if row["pair_id"] in pairs]
        destination /= f"sample_{args.limit}"

    adapters = {
        "base": None,
        "lora_a": experiment / "baseline" / "checkpoint",
        "lora_b": experiment / "counterfactual" / "checkpoint",
    }
    if args.adapter:
        adapters = {"candidate": args.adapter}
    if not args.rules_only:
        for adapter in adapters.values():
            if adapter is not None and not (adapter / "adapter_model.safetensors").is_file():
                cli.error(f"Adapter not found: {adapter}")
    destination.mkdir(parents=True, exist_ok=True)
    summary = {"base_model": settings["id"], "runs": {}}
    rule_responses = (
        json.dumps(rule_answer(row["candidates"], row["priority"]), ensure_ascii=False)
        for row in contrast
    )
    metrics, results = evaluate_rows(contrast, rule_responses)
    summary["runs"]["structured_rule"] = {"contrast": {**metrics, **paired_metrics(results)}}
    write_jsonl(destination / "structured_rule_contrast.jsonl", results)
    if not args.rules_only:
        from .modeling import load_for_generation

        for name, adapter in adapters.items():
            model, tokenizer, device = load_for_generation(settings, adapter)
            summary["runs"][name] = {}
            for dataset, rows in (("standard", standard), ("contrast", contrast)):
                print(f"{name} → {dataset} ({len(rows)})", flush=True)
                metrics, results = evaluate_rows(
                    rows, responses_for(rows, model, tokenizer, device, settings, args.batch_size)
                )
                if dataset == "contrast":
                    metrics.update(paired_metrics(results))
                    if args.adapter:
                        metrics.update(selection_metrics(results))
                summary["runs"][name][dataset] = metrics
                write_jsonl(destination / f"{name}_{dataset}.jsonl", results)
            del model, tokenizer
            write_json(destination / "metrics.json", summary)
    else:
        write_json(destination / "rule_metrics.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
