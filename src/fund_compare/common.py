"""Shared experiment settings, prompts, and data I/O."""

import argparse
import json
import tomllib
from pathlib import Path

FIELDS = {
    "risk_grade": ("위험등급", ("위험", "등급", "변동성", "안정")),
    "protected_type": ("원금보장 유형", ("원금", "손실", "보장")),
    "liquidity_conditions": ("유동성 조건", ("환매", "중도", "유동", "인출", "해지")),
    "maturity_type": ("만기 유형", ("만기", "기간", "장기", "단기")),
    "tax_type": ("과세 유형", ("세제", "세금", "절세", "과세", "공제")),
}

SYSTEM_PROMPT = (
    "너는 금융상품 비교 실습 모델이다. 질문과 제공된 상품 속성만 사용한다. "
    "후보 중 질문에 관련된 상품을 골라 설명하고, 후보에 없는 상품이나 제공되지 않은 "
    "수익률·가입 조건을 추가하지 않는다. 입력에 있는 product_id를 사용한다. "
    "각 상품에 중요한 근거 속성 최대 두 개를 골라 입력의 값을 그대로 옮긴다. "
    "evidence의 키는 risk_grade, protected_type, liquidity_conditions, maturity_type, tax_type 중 선택한다. "
    "투자전략 발췌문은 상품을 비교할 때 참고할 수 있다. "
    '출력은 {"products":[{"product_id":"P1","evidence":{"risk_grade":"원본 값"},'
    '"explanation":"상품 근거를 설명하는 한국어 문장"}]} 형식의 JSON 하나다.'
)


def parser(description):
    args = argparse.ArgumentParser(description=description)
    args.add_argument("--config", type=Path, default=Path("configs/experiment.toml"))
    return args


def read_config(path):
    with path.open("rb") as source:
        return tomllib.load(source)


def read_jsonl(path):
    with path.open(encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def write_jsonl(path, rows):
    with path.open("w", encoding="utf-8") as target:
        for row in rows:
            target.write(json.dumps(row, ensure_ascii=False) + "\n")


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def messages(example, system_prompt=None):
    if system_prompt is None:
        system_prompt = example.get("system_prompt", SYSTEM_PROMPT)
    request = example.get("request")
    if request is None:
        request = {"question": example["question"], "candidates": example["candidates"]}
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(request, ensure_ascii=False, separators=(",", ":"))},
    ]
