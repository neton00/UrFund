"""Train a LoRA adapter on the prepared examples."""

from pathlib import Path

from .common import parser, read_config, read_jsonl


def main():
    cli = parser(__doc__)
    cli.add_argument("--limit", type=int, help="학습에 사용할 최대 예시 수. 작은 실행 점검에 사용합니다.")
    cli.add_argument("--train-file", type=Path, help="기본 train.jsonl 대신 사용할 학습 분할.")
    cli.add_argument("--dev-file", type=Path, help="기본 dev.jsonl 대신 사용할 개발 분할.")
    cli.add_argument("--output", type=Path, help="별도의 실험 결과 저장 위치.")
    cli.add_argument("--epochs", type=int, help="전체 학습에 사용할 epoch 수.")
    args = cli.parse_args()
    if args.limit is not None and args.limit < 1:
        cli.error("--limit must be at least 1")
    if args.epochs is not None and (args.epochs < 1 or args.limit is not None):
        cli.error("--epochs must be positive and cannot be combined with --limit")
    config = read_config(args.config)
    settings = config["training"]
    model_settings = config["model"]
    processed = Path(config["data"]["processed"])
    output = args.output or Path(settings["output"])
    if args.limit is not None:
        output /= "smoke"
    train_rows = read_jsonl(args.train_file or processed / "train.jsonl")[:args.limit]
    dev_rows = read_jsonl(args.dev_file or processed / "dev.jsonl")[:args.limit]

    import torch
    from peft import LoraConfig, get_peft_model
    from transformers import Trainer, TrainingArguments, set_seed

    from .modeling import encode_training_example, load_base

    seed = config["data"]["seed"]
    set_seed(seed)
    model, tokenizer = load_base(model_settings)
    model = get_peft_model(model, LoraConfig(
        task_type="CAUSAL_LM",
        r=settings["lora_rank"],
        lora_alpha=settings["lora_alpha"],
        target_modules=["q_proj", "v_proj"],
        bias="none",
    ))
    checkpointing = settings.get("gradient_checkpointing", False)
    if checkpointing:
        model.config.use_cache = False
    model.print_trainable_parameters()

    def collate(examples):
        width = max(len(example["input_ids"]) for example in examples)
        padding = {"input_ids": tokenizer.pad_token_id, "attention_mask": 0, "labels": -100}
        return {
            key: torch.tensor([row[key] + [pad] * (width - len(row[key])) for row in examples], dtype=torch.long)
            for key, pad in padding.items()
        }

    max_length = model_settings["max_sequence_length"]
    train_data = [encode_training_example(example, tokenizer, max_length) for example in train_rows]
    dev_data = [encode_training_example(example, tokenizer, max_length) for example in dev_rows]
    trainer = Trainer(
        model=model,
        args=TrainingArguments(
            output_dir=str(output),
            num_train_epochs=1 if args.limit is not None else args.epochs or settings["epochs"],
            learning_rate=settings["learning_rate"],
            per_device_train_batch_size=settings["batch_size"],
            per_device_eval_batch_size=settings["batch_size"],
            gradient_accumulation_steps=settings["gradient_accumulation"],
            gradient_checkpointing=checkpointing,
            gradient_checkpointing_kwargs={"use_reentrant": False} if checkpointing else None,
            prediction_loss_only=True,
            eval_strategy="epoch",
            save_strategy="no",
            logging_steps=10,
            bf16=torch.cuda.is_available() and torch.cuda.is_bf16_supported(),
            dataloader_pin_memory=torch.cuda.is_available(),
            seed=seed,
            data_seed=seed,
            report_to=[],
            remove_unused_columns=False,
        ),
        train_dataset=train_data,
        eval_dataset=dev_data,
        data_collator=collate,
        processing_class=tokenizer,
    )
    result = trainer.train()
    trainer.save_metrics("train", result.metrics)
    trainer.save_metrics("dev", trainer.evaluate())
    trainer.save_model(output / "checkpoint")
    print(f"LoRA 어댑터 저장 위치 {output / 'checkpoint'}")


if __name__ == "__main__":
    main()
