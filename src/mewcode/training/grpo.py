"""Single-GPU Qwen3.5-4B LoRA experiment with verifiable MewCode edits."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from dataclasses import dataclass
from pathlib import Path

from .edits import EditTask, verify

MODEL = "Qwen/Qwen3.5-4B"
REVISION = "851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a"


def read_tasks(path: Path) -> list[EditTask]:
    tasks = [
        EditTask(**json.loads(line))
        for line in path.read_text("utf-8").splitlines() if line.strip()
    ]
    if not tasks or len({task.source for task in tasks}) != len(tasks):
        raise ValueError(f"{path} 不能为空，且源文件内容不能重复")
    return tasks


def load_splits(directory: Path) -> tuple[list[EditTask], list[EditTask]]:
    train = read_tasks(directory / "train.jsonl")
    evaluation = read_tasks(directory / "eval.jsonl")
    if {t.source for t in train} & {t.source for t in evaluation}:
        raise ValueError("训练集和验证集有重复源文件")
    if len({t.path for t in evaluation}) != len(evaluation):
        raise ValueError("验证集中文件名须唯一")
    return train, evaluation


def decode_call(tokenizer, ids: list[int]) -> str:
    # The tool delimiters can be special tokens. Only remove a terminal EOS.
    if not ids or ids[-1] != tokenizer.eos_token_id:
        return ""
    return tokenizer.decode(ids[:-1], skip_special_tokens=False)


@dataclass
class Rewards:
    tokenizer: object
    tasks: list[EditTask]
    log: Path
    groups: int = 0
    mixed: int = 0

    def score(self, completion_ids, task_id, **kwargs) -> list[float]:
        scores = []
        if len(set(task_id)) != 1:
            raise ValueError("每次采样应只包含一道题")
        with self.log.open("a", encoding="utf-8") as stream:
            for ids, index in zip(completion_ids, task_id, strict=True):
                task = self.tasks[index]
                text = decode_call(self.tokenizer, ids)
                reward = float(verify(task, text))
                scores.append(reward)
                row = dict(group=self.groups, path=task.path, output=text, tokens=len(ids), reward=reward)
                print(json.dumps(row, ensure_ascii=False), file=stream)
        self.groups += 1
        self.mixed += int(min(scores) < max(scores))
        return scores


def evaluate(model, tokenizer, tasks, max_tokens):
    import torch

    results = {}
    with torch.inference_mode():
        for task in tasks:
            inputs = tokenizer(task.prompt(tokenizer), return_tensors="pt").to(model.device)
            generated = model.generate(
                **inputs, do_sample=False, max_new_tokens=max_tokens,
                pad_token_id=tokenizer.pad_token_id, eos_token_id=tokenizer.eos_token_id,
            )
            text = decode_call(tokenizer, generated[0, inputs.input_ids.shape[1]:].tolist())
            results[task.path] = {"passed": verify(task, text), "output": text}
    return results


def run(args) -> None:
    train, evaluation = load_splits(args.data)
    fingerprints = {
        name: hashlib.sha256((args.data / name).read_bytes()).hexdigest()
        for name in ("train.jsonl", "eval.jsonl")
    }

    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    import torch
    from datasets import Dataset
    from peft import LoraConfig
    from transformers import AutoTokenizer, Qwen3_5ForCausalLM, set_seed
    from trl import GRPOConfig, GRPOTrainer

    if torch.cuda.device_count() != 1 or not torch.cuda.is_bf16_supported():
        raise RuntimeError("需要一张可见且支持 BF16 的 CUDA 显卡")
    set_seed(args.seed)
    source = str(args.model_dir) if args.model_dir else MODEL
    options = {"local_files_only": True} if args.model_dir else {"revision": REVISION}
    tokenizer = AutoTokenizer.from_pretrained(source, padding_side="left", **options)
    prompts = [task.prompt(tokenizer) for task in train]
    for prompt in prompts + [task.prompt(tokenizer) for task in evaluation]:
        if len(tokenizer.encode(prompt)) + args.max_tokens > 2048:
            raise ValueError("题面和预留输出长度之和超过 2048 token")
    args.output.mkdir(parents=True, exist_ok=False)
    rewards = Rewards(tokenizer, train, args.output / "samples.jsonl")
    model = Qwen3_5ForCausalLM.from_pretrained(
        source, dtype=torch.bfloat16, device_map={"": 0}, **options,
    )
    config = GRPOConfig(
        output_dir=str(args.output), max_steps=args.steps, seed=args.seed,
        per_device_train_batch_size=1, gradient_accumulation_steps=args.generations,
        num_generations=args.generations, max_completion_length=args.max_tokens,
        bf16=True, gradient_checkpointing=True, use_vllm=False,
        learning_rate=args.learning_rate, beta=0.0, loss_type="grpo", temperature=1.0,
        logging_steps=1, save_strategy="no", report_to="none",
    )
    trainer = GRPOTrainer(
        model=model, processing_class=tokenizer, args=config,
        train_dataset=Dataset.from_dict({"prompt": prompts, "task_id": list(range(len(train)))}),
        reward_funcs=[rewards.score],
        peft_config=LoraConfig(
            task_type="CAUSAL_LM", r=16, lora_alpha=32,
            target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "in_proj_qkv", "out_proj"],
        ),
    )
    policy = trainer.model
    policy.print_trainable_parameters()
    warm = None
    if args.warm_start_samples:
        from .warm_start import warm_start

        warm = warm_start(policy, tokenizer, train, args.warm_start_samples,
                          args.output, args.max_tokens)
        set_seed(args.seed)
    trainer.train()
    peak = torch.cuda.max_memory_allocated() / 2**30
    # Standard LoRA B matrices start at zero. Check for an actual update.
    initial = {}
    if warm:
        from safetensors.torch import load_file

        initial = load_file(args.output / "warm-adapter" / "adapter_model.safetensors")
    updated = False
    for name, param in policy.named_parameters():
        if not param.requires_grad:
            continue
        if not torch.isfinite(param).all().item():
            raise RuntimeError(f"检测到无效权重 {name}")
        if ".lora_B." in name:
            if warm:
                key = name.replace(".default.weight", ".weight")
                updated |= not torch.equal(initial[key], param.detach().cpu())
            else:
                updated |= bool(torch.count_nonzero(param).item())
    policy.eval()
    policy.gradient_checkpointing_disable()
    if updated:
        policy.save_pretrained(args.output / "adapter")
    summary = {
        "warm_start": warm,
        "model": source, "revision": options.get("revision"), "seed": args.seed,
        "learning_rate": args.learning_rate,
        "data_sha256": fingerprints, "device": torch.cuda.get_device_name(),
        "steps": trainer.state.global_step, "generations": args.generations,
        "max_tokens": args.max_tokens, "groups": rewards.groups, "mixed_groups": rewards.mixed,
        "adapter_updated": updated, "peak_allocated_gib": round(peak, 2),
        "metrics": trainer.state.log_history,
    }
    report = args.output / "report.json"
    report.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    if not updated:
        raise RuntimeError("LoRA 权重未改变，请检查采样结果和组内奖励差异")
    with policy.disable_adapter():
        summary["before"] = evaluate(policy, tokenizer, evaluation, args.max_tokens)
    summary["after"] = evaluate(policy, tokenizer, evaluation, args.max_tokens)
    report.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"报告已保存到 {report}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--warm-start-samples", type=Path, help="仅限同一训练集的 samples.jsonl")
    parser.add_argument("--model-dir", type=Path, help="本地 Qwen3.5-4B 目录，默认按固定版本下载")
    parser.add_argument("--data", type=Path, default=Path("examples/training"))
    parser.add_argument("--output", type=Path, required=True, help="新建的实验目录")
    parser.add_argument("--steps", type=int, default=4)
    parser.add_argument("--generations", type=int, choices=[2, 4], default=4)
    parser.add_argument("--max-tokens", type=int, default=160)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--learning-rate", type=float, default=1e-5)
    args = parser.parse_args()
    if not math.isfinite(args.learning_rate) or args.learning_rate <= 0:
        parser.error("学习率必须是正的有限数")
    if args.steps < 1 or args.max_tokens < 1:
        parser.error("训练步数和输出长度必须为正数")
    if args.output.exists():
        parser.error("输出目录已存在，请换一个新目录")
    run(args)


if __name__ == "__main__":
    main()
