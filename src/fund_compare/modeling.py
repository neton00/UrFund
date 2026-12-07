"""Model loading and generation shared by training and evaluation."""

import json

import torch
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer

from .common import messages


def load_base(settings):
    revision = settings.get("revision")
    tokenizer = AutoTokenizer.from_pretrained(settings["id"], revision=revision, trust_remote_code=False)
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token
    dtype = torch.bfloat16 if torch.cuda.is_available() and torch.cuda.is_bf16_supported() else torch.float32
    model = AutoModelForCausalLM.from_pretrained(
        settings["id"], revision=revision, dtype=dtype, use_safetensors=True, trust_remote_code=False,
    )
    return model, tokenizer


def load_for_generation(settings, adapter=None):
    model, tokenizer = load_base(settings)
    if adapter:
        model = PeftModel.from_pretrained(model, adapter)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    return model.to(device).eval(), tokenizer, device


def encode_training_example(example, tokenizer, max_length):
    conversation = messages(example)
    prompt_text = tokenizer.apply_chat_template(conversation, tokenize=False, add_generation_prompt=True)
    target = json.dumps(example["target"], ensure_ascii=False, separators=(",", ":"))
    full_text = tokenizer.apply_chat_template(
        conversation + [{"role": "assistant", "content": target}],
        tokenize=False,
        add_generation_prompt=False,
    )
    if not full_text.startswith(prompt_text):
        raise ValueError(f'채팅 템플릿의 답변 경계를 찾을 수 없습니다. 예시 ID {example["id"]}')
    prompt_ids = tokenizer(prompt_text, add_special_tokens=False)["input_ids"]
    answer_ids = tokenizer(full_text[len(prompt_text):], add_special_tokens=False)["input_ids"]
    input_ids = prompt_ids + answer_ids
    if len(input_ids) > max_length:
        raise ValueError(f'예시 {example["id"]}에 {len(input_ids)}개 토큰이 필요합니다. max_sequence_length를 확인하세요.')
    return {
        "input_ids": input_ids,
        "attention_mask": [1] * len(input_ids),
        "labels": [-100] * len(prompt_ids) + answer_ids,
    }


def generate_batch(examples, model, tokenizer, device, max_new_tokens, *, system_prompt=None):
    prompts = [
        tokenizer.apply_chat_template(messages(example, system_prompt), tokenize=False, add_generation_prompt=True)
        for example in examples
    ]
    tokenizer.padding_side = "left"
    batch = tokenizer(
        prompts, add_special_tokens=False, padding=True, return_token_type_ids=False, return_tensors="pt"
    ).to(device)
    with torch.inference_mode():
        output = model.generate(
            **batch,
            do_sample=False,
            max_new_tokens=max_new_tokens,
            pad_token_id=tokenizer.pad_token_id,
        )
    responses = output[:, batch["input_ids"].shape[1]:]
    return [text.strip() for text in tokenizer.batch_decode(responses, skip_special_tokens=True)]


def generate(example, model, tokenizer, device, max_new_tokens):
    return generate_batch([example], model, tokenizer, device, max_new_tokens)[0]
