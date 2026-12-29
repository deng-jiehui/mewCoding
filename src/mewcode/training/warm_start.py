"""Replay verified training calls only. Never consume an evaluation report."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .edits import EditTask, verify


def verified_calls(tasks: list[EditTask], raw: bytes) -> list[tuple[EditTask, str]]:
    """Keep one shortest correct call per training task in stable training order."""
    allowed = {t.path: t for t in tasks}
    if len(allowed) != len(tasks):
        raise ValueError("训练文件名必须唯一，才能关联采样记录")
    best = {}
    for line in raw.decode("utf-8").splitlines():
        row = json.loads(line)
        task = allowed.get(row["path"])
        if task is None:
            raise ValueError("采样记录包含训练集以外的任务")
        if row["reward"] != 1:
            continue
        text = row["output"]
        if not verify(task, text):
            raise ValueError("标记成功的工具调用未通过重新验证")
        if task.path not in best or len(text) < len(best[task.path]):
            best[task.path] = text
    if not best:
        raise ValueError("缺少已验证的成功轨迹")
    return [(task, best[task.path]) for task in tasks if task.path in best]


def encode_call(tokenizer, task, text, max_tokens):
    return encode_completion(tokenizer, task.prompt(tokenizer), text, max_tokens)


def encode_completion(tokenizer, prompt_text, text, max_tokens):
    prompt = tokenizer.encode(prompt_text, add_special_tokens=False)
    response = tokenizer.encode(text, add_special_tokens=False)
    if tokenizer.eos_token_id in response or len(response) + 1 > max_tokens:
        raise ValueError("预热样本缺少有效的完整回复")
    response.append(tokenizer.eos_token_id)
    if len(prompt) + len(response) > 2048:
        raise ValueError("预热样本超过上下文预算")
    return prompt + response, [-100] * len(prompt) + response


def warm_start(policy, tokenizer, tasks, samples: Path, output: Path, max_tokens: int):
    """One pass of completion-only SFT on the existing LoRA, before GRPO."""
    raw = samples.read_bytes()
    calls = verified_calls(tasks, raw)
    encoded = [encode_call(tokenizer, task, text, max_tokens) for task, text in calls]
    stats = fit_completions(policy, encoded)
    for stat, (task, _) in zip(stats, calls, strict=True):
        stat["path"] = task.path
    policy.save_pretrained(output / "warm-adapter")
    summary = dict(samples_sha256=hashlib.sha256(raw).hexdigest(), learning_rate=1e-5, updates=stats)
    (output / "warm.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def fit_completions(policy, encoded, *, optimizer=None):
    """One optimizer step per encoded completion on a trainable LoRA."""
    import torch

    params = [p for p in policy.parameters() if p.requires_grad]
    if optimizer is None:
        optimizer = torch.optim.AdamW(params, lr=1e-5, weight_decay=0.0)
    policy.train()
    stats = []
    for tokens, labels in encoded:
        optimizer.zero_grad(set_to_none=True)
        with torch.autocast("cuda", dtype=torch.bfloat16):
            loss = policy(
                input_ids=torch.tensor([tokens], device=policy.device),
                labels=torch.tensor([labels], device=policy.device),
                use_cache=False,
            ).loss
        if not torch.isfinite(loss):
            raise RuntimeError("Nonfinite warm-start loss")
        loss.backward()
        norm = torch.nn.utils.clip_grad_norm_(params, 1.0, error_if_nonfinite=True)
        optimizer.step()
        stats.append(dict(loss=loss.item(), grad_norm=norm.item(),
                          total_tokens=len(tokens), supervised_tokens=sum(x != -100 for x in labels)))
    optimizer.zero_grad(set_to_none=True)
    if not any(s["grad_norm"] > 0 for s in stats):
        raise RuntimeError("No warm-start gradient")
    return stats
