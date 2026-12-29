"""Probe a saved edit adapter on a fixed training trajectory, without generation."""

import argparse
import hashlib
import json
import os
from pathlib import Path

from mewcode.training.grpo import read_tasks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("model", "train", "samples", "output"):
        parser.add_argument("--" + option, type=Path, required=True)
    parser.add_argument("--adapters", nargs="+", type=Path, required=True)
    args = parser.parse_args()
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["USE_HUB_KERNELS"] = "0"
    import torch
    from peft import PeftModel
    from transformers import AutoTokenizer, Qwen3_5ForCausalLM

    tasks = read_tasks(args.train)
    samples = [json.loads(line) for line in args.samples.read_text("utf-8").splitlines()]
    ref = next(s for s in samples if s["reward"] == 1)
    task = next(t for t in tasks if t.path == ref["path"])
    tokenizer = AutoTokenizer.from_pretrained(args.model, local_files_only=True)
    prompt = tokenizer.encode(task.prompt(tokenizer), add_special_tokens=False)
    completion = tokenizer.encode(ref["output"], add_special_tokens=False)
    if not completion or len(prompt) + len(completion) > 2048:
        raise ValueError("Invalid trajectory length")
    ids = torch.tensor([prompt + completion[:-1]], device="cuda")
    target = torch.tensor(completion, device="cuda")
    base = Qwen3_5ForCausalLM.from_pretrained(
        args.model, dtype=torch.bfloat16, device_map={"": 0}, local_files_only=True,
    ).eval()

    @torch.inference_mode()
    def logits(model):
        output = model(ids, use_cache=False, logits_to_keep=len(completion))
        return output.logits[0].float()

    original = logits(base)
    results = []
    for index, path in enumerate(args.adapters):
        name = f"trial{index}"
        if index == 0:
            policy = PeftModel.from_pretrained(base, path, adapter_name=name, local_files_only=True)
        else:
            policy.load_adapter(path, adapter_name=name, local_files_only=True)
        policy.set_adapter(name)
        policy.eval()
        with policy.disable_adapter():
            control = logits(policy)
        if not torch.equal(original, control):
            raise RuntimeError("Disabled adapter differs from the base")
        active = logits(policy)
        if not torch.isfinite(active).all():
            raise RuntimeError("Nonfinite logits")
        delta = active - original
        weights = [p.detach() for key, p in policy.named_parameters() if f".lora_B.{name}." in key]
        if not weights:
            raise RuntimeError("No LoRA B matrices")
        row = dict(
            sha256=hashlib.sha256((path / "adapter_model.safetensors").read_bytes()).hexdigest(),
            b_matrices=len(weights), nonzero_b=sum(int(torch.count_nonzero(w)) for w in weights),
            b_elements=sum(w.numel() for w in weights), disabled_exact=True,
            mean_abs=float(delta.abs().mean()), max_abs=float(delta.abs().max()),
            top1_changes=int((active.argmax(-1) != original.argmax(-1)).sum()),
            nll_delta=float(torch.nn.functional.cross_entropy(active, target)
                            - torch.nn.functional.cross_entropy(original, target)),
        )
        print(row, flush=True)
        results.append(row)
    report = dict(task=task.path, positions=len(completion), trials=results)
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(report, f, indent=2)


if __name__ == "__main__":
    main()
