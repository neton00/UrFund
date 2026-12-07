"""Measure prompt-only changes and check written risk/maturity comparisons."""

import json
import random
import re
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

from .common import SYSTEM_PROMPT, parser, read_config, read_jsonl, write_json, write_jsonl
from .compare_variants import fully_correct, paired_metrics
from .contrast import MATURITY, RISK, candidate_names, comparison_candidates, grade, make_rows, months
from .evaluate import read_prediction, score
from .prepare import normalize

STRICT_PROMPT = (
    "너는 금융상품 비교 실습 모델이다. 후보는 두 상품이다. 고객이 명시한 우선조건을 파악하고 "
    "그 조건에 맞는 상품을 반드시 하나만 선택한다. "
    "위험등급 숫자가 클수록 위험은 낮다. 만기 유형에 표시된 기간이 작을수록 만기가 짧다. "
    "evidence에 선택 상품의 risk_grade와 maturity_type 원문 값을 모두 그대로 넣는다. "
    "explanation에는 선택 상품을 먼저 쓰고 다른 상품과 비교하는 짧은 한 문장만 쓴다. "
    '설명 형식의 예시는 "P1은 P2보다 위험이 낮고 만기가 깁니다."이다. '
    "예시의 ID와 표현을 그대로 쓰지 말고 비교 결과에 맞게 ID와 낮고/높고, 짧습니다/깁니다를 바꾼다. "
    '출력은 JSON 하나이며 products 배열의 길이는 1이다. 형식은 '
    '{"products":[{"product_id":"선택 ID","evidence":{"risk_grade":"원문","maturity_type":"원문"},'
    '"explanation":"두 상품의 위험과 만기를 비교하는 문장"}]}이다.'
)

REVIEW_QUESTIONS = {
    RISK: (
        "자금을 당장 돌려받을 필요는 없어요. 어느 후보가 손실 위험을 덜 부담하는지 골라주고 만기 차이도 설명해 주세요.",
        "돈을 맡겨두는 시간이 조금 늘어도 괜찮습니다. 위험을 먼저 줄이려면 두 상품 중 하나만 골라 이유를 알려주세요.",
    ),
    MATURITY: (
        "투자금 회수 계획이 있어 계약 기간이 짧은 쪽을 먼저 보고 싶어요. 어떤 상품을 골라야 하는지와 감수할 위험을 설명해 주세요.",
        "두 상품에서 원금을 더 빨리 돌려받는 일정이 우선이에요. 감수할 위험을 함께 비교해서 후보 하나를 골라주세요.",
    ),
}

CANONICAL = re.compile(
    r"^\s*(P\d+)(?:은|는|이|가)?\s+(P\d+)\s*보다\s+"
    r"위험(?:은|이)?\s*(?:더\s*)?(낮고|높고)\s*[,，]?\s*"
    r"만기(?:는|가)?\s*(?:더\s*)?(짧습니다|깁니다|길어요|짧아요)\s*\.?\s*$"
)
REFERENCE = re.compile(r"\b(P\d+)(?=\s|\(|보다)\s*(?:\([^\n.]*?\))?\s*보다")
RISK_DIRECTION = re.compile(r"위험(?:은|이)?\s*(?:더\s*)?(낮|높)")
TERM_DIRECTION = re.compile(r"만기(?:는|가)?\s*(?:더\s*)?(짧|길|깁)")
SUBJECT = re.compile(r"^\s*(P\d+)(?=\s|[은는이가의(]|$)")


def pair_names(candidates):
    return frozenset(normalize(item["product_name"]) for item in candidates)


def build_review(directory):
    previous = [
        row
        for filename in ("train.jsonl", "dev.jsonl", "test.jsonl", "contrast/train.jsonl", "contrast/test.jsonl")
        for row in read_jsonl(directory / filename)
    ]
    previous_names = candidate_names(previous)
    previous_pairs = {
        pair_names(pair) for row in previous for pair in combinations(row["candidates"], 2)
    }
    by_type = comparison_candidates(read_jsonl(directory / "catalog.jsonl"))
    rng = random.Random(73)
    chosen = []
    chosen_names = set()
    used = set()
    available_by_type = {}
    for kind in sorted(by_type):
        available = [
            pair for pair in by_type[kind]
            if pair_names(pair) not in previous_pairs and pair_names(pair) - previous_names
        ]
        rng.shuffle(available)
        if available:
            available_by_type[kind] = available
    for require_unique in (True, False):
        remaining = {kind: iter(pairs) for kind, pairs in available_by_type.items()}
        while remaining and len(chosen) < 12:
            for kind, iterator in list(remaining.items()):
                for pair in iterator:
                    names = pair_names(pair)
                    if names in chosen_names or (require_unique and names & used):
                        continue
                    chosen.append(pair)
                    chosen_names.add(names)
                    used.update(names)
                    break
                else:
                    del remaining[kind]
                if len(chosen) == 12:
                    break
    if len(chosen) != 12:
        raise ValueError(f"Expected 12 pairs, got {len(chosen)}.")
    rows = make_rows(chosen, "test", rng)
    for row in rows:
        row["id"] = row["id"].replace("contrast-test-", "prompt-review-")
        row["pair_id"] = row["pair_id"].replace("contrast-test-", "prompt-review-")
        row["question"] = REVIEW_QUESTIONS[row["priority"]][row["variant"]]
    return rows, {
        "pairs": len(chosen), "questions": len(rows),
        "unique_products": len(used),
        "products_unseen_in_previous_splits": len(used - previous_names),
        "pairs_in_previous_splits": sum(pair_names(pair) in previous_pairs for pair in chosen),
    }


def verify_comparison(candidates, prediction):
    if prediction is None or len(prediction) != 1:
        return "unverified"
    item = prediction[0]
    selected = item["product_id"]
    products = {product["product_id"]: product for product in candidates}
    if selected not in products or len(products) != 2:
        return "unverified"
    other = next(key for key in products if key != selected)
    first, second = products[selected], products[other]
    risk_is_lower = grade(first[RISK]) > grade(second[RISK])
    maturity_is_shorter = months(first[MATURITY]) < months(second[MATURITY])
    explanation = item["explanation"].strip()
    sentence = CANONICAL.fullmatch(explanation)
    if sentence:
        subject, reference, risk, maturity = sentence.groups()
        equal = (
            subject == selected and reference == other
            and risk.startswith("낮") == risk_is_lower
            and maturity.startswith("짧") == maturity_is_shorter
        )
        return "verified" if equal else "contradiction"

    # Longer legacy sentences can expose errors, but are not automatically verified.
    subject = SUBJECT.match(explanation)
    if not subject or subject[1] != selected:
        return "unverified"
    for reference in REFERENCE.finditer(explanation):
        if reference[1] != other:
            continue
        clause = re.split(r"[.!?\n]", explanation[reference.end():], maxsplit=1)[0]
        risk = RISK_DIRECTION.search(clause)
        maturity = TERM_DIRECTION.search(clause)
        if (risk and (risk[1] == "낮") != risk_is_lower) or (
            maturity and (maturity[1] == "짧") != maturity_is_shorter
        ):
            return "contradiction"
    return "unverified"


def measure(rows, responses):
    results = []
    verified_by_pair = defaultdict(dict)
    for row, response in zip(rows, responses, strict=True):
        prediction = read_prediction(response)
        verification = verify_comparison(row["candidates"], prediction)
        expected = row["target"]["products"][0]["product_id"]
        result = {
            **row,
            "generation": response,
            "scores": score(row, prediction),
            "single_selection": prediction is not None and len(prediction) == 1,
            "top1_correct": bool(prediction and prediction[0]["product_id"] == expected),
            "comparison_status": verification,
        }
        results.append(result)
        verified_by_pair[row["pair_id"]][row["priority"], row["variant"]] = (
            fully_correct(result) and verification == "verified"
        )
    metrics = {
        **paired_metrics(results),
        "questions": len(results),
        "single_selection_count": sum(item["single_selection"] for item in results),
        "top1_correct_count": sum(item["top1_correct"] for item in results),
        "comparison_statuses": dict(Counter(item["comparison_status"] for item in results)),
        "fully_correct_and_verified_count": sum(
            fully_correct(item) and item["comparison_status"] == "verified" for item in results
        ),
        "verified_pair_success_count": sum(
            values[RISK, 0] and values[MATURITY, 0] for values in verified_by_pair.values()
        ),
    }
    return metrics, results


def main():
    cli = parser(__doc__)
    cli.add_argument("--prepare-only", action="store_true")
    cli.add_argument("--batch-size", type=int, default=12)
    args = cli.parse_args()
    if args.batch_size < 1:
        cli.error("Batch size must be positive.")
    config = read_config(args.config)
    experiment = Path(config["training"]["output"])
    destination = experiment / "prompt_review"
    destination.mkdir(parents=True, exist_ok=True)
    rows, summary = build_review(Path(config["data"]["processed"]))
    write_jsonl(destination / "questions.jsonl", rows)
    write_json(destination / "data_summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    if args.prepare_only:
        return

    import torch

    from .modeling import generate_batch, load_for_generation

    if not torch.cuda.is_available():
        raise RuntimeError("CUDA is required for this evaluation run.")
    config_model = config["model"]
    metrics = {"data": summary, "runs": {}}
    for name, directory in (("lora_a", "baseline"), ("lora_b", "counterfactual")):
        checkpoint = experiment / directory / "checkpoint"
        model, tokenizer, device = load_for_generation(config_model, checkpoint)
        metrics["runs"][name] = {}
        for label, prompt in (("original", SYSTEM_PROMPT), ("single_with_comparison", STRICT_PROMPT)):
            print(f"{name} / {label}", flush=True)
            responses = []
            for start in range(0, len(rows), args.batch_size):
                responses.extend(generate_batch(
                    rows[start:start + args.batch_size], model, tokenizer, device,
                    config_model["max_new_tokens"], system_prompt=prompt,
                ))
                print(f"  {len(responses)}/{len(rows)}", flush=True)
            stats, results = measure(rows, responses)
            metrics["runs"][name][label] = stats
            write_jsonl(destination / f"{name}_{label}.jsonl", results)
            write_json(destination / "metrics.json", metrics)
        del model, tokenizer
    print(json.dumps(metrics, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
