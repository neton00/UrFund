"""Run a single prepared example through the base model or an adapter."""

import json
from pathlib import Path

from .common import parser, read_config, read_jsonl


def main():
    cli = parser(__doc__)
    cli.add_argument("--adapter", type=Path, help="LoRA 어댑터 폴더. 생략하면 기반 모델을 사용합니다.")
    cli.add_argument("--row", type=int, default=0, help="최종 평가 데이터의 0부터 시작하는 행 번호.")
    args = cli.parse_args()
    if args.adapter and not args.adapter.is_dir():
        cli.error(f"LoRA 어댑터 폴더를 찾을 수 없습니다. {args.adapter}")
    config = read_config(args.config)
    rows = read_jsonl(Path(config["data"]["processed"]) / "test.jsonl")
    if not 0 <= args.row < len(rows):
        cli.error(f"행 번호 범위는 0부터 {len(rows) - 1}까지입니다.")

    from .modeling import generate, load_for_generation

    model, tokenizer, device = load_for_generation(config["model"], args.adapter)
    example = rows[args.row]
    print(json.dumps({key: example[key] for key in ("id", "question", "candidates")}, ensure_ascii=False, indent=2))
    print("\n생성 결과")
    print(generate(example, model, tokenizer, device, config["model"]["max_new_tokens"]))


if __name__ == "__main__":
    main()
