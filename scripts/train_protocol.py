"""Distill verified two-turn training trajectories without a decoding constraint."""

import argparse
import hashlib
import json
from pathlib import Path

from mewcode.training.warm_start import encode_completion, fit_completions
from mewcode.training.workspace import FEEDBACK, load_cases, prompt
from scripts.audit_protocol import summarize
from scripts.eval_protocol import structured


def trajectories(cases, digest, base, serial):
    for arm, report in (("M0H0", base), ("M0HC", serial)):
        if report["arm"] != arm or report["split"] != "train" or report["sha256"] != digest:
            raise ValueError("Expected matching training rollouts")
        summarize(cases, report, base)
    items = []
    seen = set()
    for case, old, new in zip(cases, base["rows"], serial["rows"], strict=True):
        if case["split"] != "train":
            raise ValueError("Training cases only")
        if case["group"] == "cross" and not old["passed"] and new["passed"]:
            turns = new["turns"]
            failed = old["turns"][0]
            prefix = turns[0]["text"] + "\n<tool_call>"
            if (failed["status"] != "invalid_call" or len(structured(failed["text"])) != 2
                    or not failed["text"].startswith(prefix)
                    or [t["status"] for t in turns] != ["applied", "applied"]
                    or len({structured(t["text"])[0]["path"] for t in turns}) != 2):
                raise ValueError("Unverified serial recovery")
        elif case["group"] == "single" and old["passed"]:
            turns = old["turns"]
            if [t["status"] for t in turns] != ["applied", "done"]:
                raise ValueError("Expected single edit retention")
        else:
            continue
        key = tuple(sorted(case["files"].items()))
        if key in seen or case["issue"] in seen:
            raise ValueError("Duplicate training task")
        seen.update([key, case["issue"]])
        items.append((case, [t["text"] for t in turns]))
    if not items or sum(c["group"] == "cross" for c, _ in items) * 2 != len(items):
        raise ValueError("Expected balanced recoveries and retention")
    return items


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("train", "collection", "model", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    digest = hashlib.sha256(args.train.read_bytes()).hexdigest()
    items = trajectories(load_cases(args.train, "train"), digest, *[
        json.loads((args.collection / name).read_text("utf-8"))
        for name in ["M0H0.json", "M0HC.json"]
    ])
    import torch
    from peft import LoraConfig, get_peft_model
    from transformers import AutoTokenizer, Qwen3_5ForCausalLM, set_seed

    set_seed(42)
    tok = AutoTokenizer.from_pretrained(args.model, local_files_only=True)
    encoded = []
    for case, texts in items:
        previous = None
        for text in texts:
            query = prompt(tok, case["issue"], case["files"], False, previous)
            encoded.append(encode_completion(tok, query, text, 160))
            previous = (text, FEEDBACK["applied"])
    args.output.mkdir(parents=True, exist_ok=False)
    model = Qwen3_5ForCausalLM.from_pretrained(
        args.model, local_files_only=True, dtype=torch.bfloat16, device_map={"": 0},
    )
    policy = get_peft_model(model, LoraConfig(
        task_type="CAUSAL_LM", r=16, lora_alpha=32,
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "in_proj_qkv", "out_proj"],
    ))
    stats = fit_completions(policy, encoded)
    policy.save_pretrained(args.output / "adapter")
    summary = dict(tasks=[c["id"] for c, _ in items], seed=42, learning_rate=1e-5,
                   dataset_sha256=digest, encoded_sha256=hashlib.sha256(
                       json.dumps(encoded).encode()).hexdigest(), updates=stats)
    (args.output / "training.json").write_text(json.dumps(summary, indent=2), "utf-8")
    print("Verified trajectories", len(items), "updates", len(stats))


if __name__ == "__main__":
    main()
