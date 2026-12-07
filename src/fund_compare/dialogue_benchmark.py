"""Compare instruction models on the same Korean follow-up replies."""

import gc
import json
import statistics
from pathlib import Path
from time import perf_counter

from .catalog_db import FUND_TYPES
from .common import parser, read_config, write_json, write_jsonl
from .contrast import MATURITY, RISK
from .theme_search import THEMES

QWEN3 = {"id": "Qwen/Qwen3-4B-Instruct-2507", "revision": "cdbee75f17c01a7cc42f958dc650907174af0554"}
MAX_NEW_TOKENS = 112
ACTIONS = ("update", "clarify", "unsupported", "product_details", "about")
SYSTEM_PROMPT = (
    '당신은 한국어 펀드 비교 대화의 해석기다. 직전 질문, 현재 조건, 새 사용자 답변을 함께 읽고 '
    '직접 답하거나 변경한 조건만 기록한다. 비교 상품을 추천하거나 문장을 만들어 설명하지 않는다. '
    '정확히 {"action":"...","updates":{...}} 형태의 JSON 객체 하나만 출력한다.\n'
    'action은 update, clarify, unsupported, product_details, about 중 하나다. '
    '답이 모호하거나 숫자 단위가 빠졌거나 사용자가 결정을 미루면 clarify, 수익률·수수료·원금 보장·중도 '
    '환매 등 제공하지 않는 비교 기준이 필수라면 unsupported, 직전 후보를 설명해 달라는 질문은 '
    'product_details, UrFund의 정체나 역할 질문은 about이다. update 외에는 updates를 {}로 둔다.\n'
    'update의 키는 max_maturity_months, product_type, preferred_product_type, priority, theme 중 필요한 것만 쓴다. '
    '최대 만기는 개월 정수로 환산하고, 제한을 원하지 않으면 null이다. 투자할 수 있는 기간으로 말한 특정 '
    '기간도 최대 만기로 해석한다. 최소 만기, 정확히 일치하는 만기, 범위와 최대 만기가 불분명한 대답은 '
    'clarify다. product_type은 지원 목록의 한 항목 또는 전체 유형을 허용하면 null이다. 특정 유형을 '
    '선호하지만 다른 유형도 허용한다고 하면 product_type=null과 preferred_product_type에 해당 유형을 '
    '함께 기록한다. 지원하지 않는 유형만 요구하면 unsupported다. priority는 낮은 손실 위험을 우선하면 '
    f'{RISK}, 짧은 만기를 우선하면 {MATURITY}다. theme은 직전 질문에서 제안한 주제를 수락하면 그 이름, '
    '거절하고 전체 주제를 허용하면 null이다. 단순 수락·거절은 직전 질문이 명확히 묻는 대상에 연결한다. '
    '사용자가 말하지 않은 조건을 추정하거나 기존 조건을 반복해서 기록하지 않는다.\n'
    '예: 최대 만기를 물었을 때 “십팔 개월쯤이요” → {"action":"update","updates":{"max_maturity_months":18}}. '
    '유형을 물었을 때 “아직 모르겠어서 조금 생각해 볼래요” → {"action":"clarify","updates":{}}.'
)


def make_example(case):
    return {"system_prompt": SYSTEM_PROMPT, "request": {
        "지원 상품 유형": FUND_TYPES,
        "직전 질문": case["question"],
        "현재 조건": case["state"],
        "사용자 답변": case["reply"],
    }}


def parse_answer(raw):
    try:
        answer = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(answer, dict) or answer.keys() != {"action", "updates"}:
        return None
    action, updates = answer["action"], answer["updates"]
    if action not in ACTIONS or not isinstance(updates, dict):
        return None
    if action != "update":
        return answer if not updates else None
    allowed = {
        "max_maturity_months": lambda value: value is None or type(value) is int and 1 <= value <= 1200,
        "product_type": lambda value: value in (*FUND_TYPES, None),
        "preferred_product_type": lambda value: value in (*FUND_TYPES, None),
        "priority": lambda value: value in (RISK, MATURITY),
        "theme": lambda value: value in (*THEMES, None),
    }
    if not updates or any(key not in allowed or not allowed[key](value) for key, value in updates.items()):
        return None
    return answer


def measure_model(settings, cases):
    import torch

    from .modeling import generate_batch, load_for_generation

    torch.cuda.empty_cache()
    torch.cuda.reset_peak_memory_stats()
    model, tokenizer, device = load_for_generation(settings)
    generate_batch([make_example(cases[0])], model, tokenizer, device, MAX_NEW_TOKENS)
    torch.cuda.synchronize()
    predictions = []
    for case in cases:
        started = perf_counter()
        raw = generate_batch([make_example(case)], model, tokenizer, device, MAX_NEW_TOKENS)[0]
        torch.cuda.synchronize()
        parsed = parse_answer(raw)
        predictions.append({
            "id": case["id"], "group": case["group"], "expected": case["expected"],
            "parsed": parsed, "raw": raw, "correct": parsed == case["expected"],
            "latency_ms": round(1000 * (perf_counter() - started), 1),
        })
    latencies = [item["latency_ms"] for item in predictions]
    groups = {}
    for group in sorted({case["group"] for case in cases}):
        matching = [item for item in predictions if item["group"] == group]
        groups[group] = {"exact": sum(item["correct"] for item in matching), "total": len(matching)}
    metrics = {
        "model": settings["id"], "revision": settings["revision"], "total": len(cases),
        "exact": sum(item["correct"] for item in predictions),
        "valid_schema": sum(item["parsed"] is not None for item in predictions),
        "correct_action": sum(item["parsed"] is not None and item["parsed"]["action"] == item["expected"]["action"]
                              for item in predictions),
        "false_updates": sum(item["parsed"] is not None and item["parsed"]["action"] == "update"
                             and item["expected"]["action"] != "update" for item in predictions),
        "non_update_cases": sum(item["expected"]["action"] != "update" for item in predictions),
        "median_latency_ms": round(statistics.median(latencies), 1),
        "p90_latency_ms": round(statistics.quantiles(latencies, n=10, method="inclusive")[8], 1),
        "peak_allocated_gpu_mib": round(torch.cuda.max_memory_allocated() / 1024**2),
        "by_group": groups,
    }
    del model, tokenizer
    gc.collect()
    torch.cuda.empty_cache()
    return metrics, predictions


def main():
    import torch

    cli = parser(__doc__)
    cli.add_argument("--cases", type=Path, default=Path("tests/fixtures/dialogue_interpretation_cases.json"))
    cli.add_argument("--output", type=Path)
    args = cli.parse_args()
    if not torch.cuda.is_available():
        cli.error("GPU 메모리와 응답 시간을 비교하려면 CUDA가 필요합니다.")
    config = read_config(args.config)
    output = args.output or Path(config["training"]["output"]) / "dialogue_interpretation"
    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    if len(cases) < 2 or len({case["id"] for case in cases}) != len(cases):
        cli.error("고유 ID를 가진 평가 사례가 최소 두 개 필요합니다.")
    if any(parse_answer(json.dumps(case["expected"])) is None for case in cases):
        cli.error("평가 기준 답변이 출력 형식에 맞지 않습니다.")
    output.mkdir(parents=True, exist_ok=True)
    report = {"gpu": torch.cuda.get_device_name(), "max_new_tokens": MAX_NEW_TOKENS, "models": {}}
    for key, settings in (("qwen25", config["model"]), ("qwen3", QWEN3)):
        print(f'실행 중 {settings["id"]} ({len(cases)}문항)', flush=True)
        summary, predictions = measure_model(settings, cases)
        report["models"][key] = summary
        write_jsonl(output / f"{key}_predictions.jsonl", predictions)
        print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    write_json(output / "metrics.json", report)


if __name__ == "__main__":
    main()
