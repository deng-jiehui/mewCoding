"""Train equal-size LoRAs with one recovered training task swapped."""

import argparse
import hashlib
import json
from copy import deepcopy
from pathlib import Path

from mewcode.training.warm_start import encode_completion, fit_completions
from mewcode.training.workspace import load_cases, passes, prompt, step
from scripts.audit_retries import audit_arm
from scripts.retry_workspace import DIAGNOSTICS, PROCEDURE, failures


def pair(train, source, probes, folder):
    chosen = failures(train, source, probes)
    cases = load_cases(train, "train")
    by_id = {c["id"]: c for c in cases}
    shared = []
    for case, row in zip(cases, source["rows"], strict=True):
        if not row["passed"]:
            continue
        if [t["status"] for t in row["turns"]] != ["applied", "done"]:
            raise ValueError("Expected direct baseline edits")
        shared.append((case, row["turns"][0]["text"]))
    plain, controls = audit_arm(chosen, probes, folder, "M0", "plain")
    _, feedback = audit_arm(chosen, probes, folder, "M0", "feedback")
    new = sorted(set(feedback) - set(plain["solved"]))
    if not shared or len(controls) != 1 or len(new) != 1:
        raise ValueError("Expected exactly one replacement and one control")
    control = next(iter(controls))
    pairs = {}
    for arm, key, examples in (("control", control, controls), ("replacement", new[0], feedback)):
        items = shared + [(by_id[key], examples[key]["output"])]
        if len({c["issue"] for c, _ in items}) != len(items):
            raise ValueError("Duplicate issue")
        for case, text in items:
            status, files = step(case["files"], text)
            if status != "applied" or not passes(files, case["checks"]):
                raise ValueError("Unverified training action")
            if any(h in case["issue"] + text for h in [PROCEDURE, *DIAGNOSTICS.values()]):
                raise ValueError("Guidance in training example")
        pairs[arm] = items
    return pairs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("train", "source", "probes", "results", "model", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    pairs = pair(args.train, json.loads(args.source.read_text("utf-8")),
                 json.loads(args.probes.read_text("utf-8")), args.results)
    import torch
    from peft import LoraConfig, get_peft_model
    from transformers import AutoTokenizer, Qwen3_5ForCausalLM, set_seed

    set_seed(42)
    tok = AutoTokenizer.from_pretrained(args.model, local_files_only=True)
    datasets = {
        arm: [encode_completion(tok, prompt(tok, c["issue"], c["files"], False), text, 160)
              for c, text in items]
        for arm, items in pairs.items()
    }
    shared = datasets["control"][:-1]
    if datasets["replacement"][:-1] != shared:
        raise ValueError("Expected identical prefix")
    args.output.mkdir(parents=True, exist_ok=False)
    model = Qwen3_5ForCausalLM.from_pretrained(
        args.model, local_files_only=True, dtype=torch.bfloat16, device_map={"": 0},
    )
    policy = get_peft_model(model, LoraConfig(
        task_type="CAUSAL_LM", r=16, lora_alpha=32,
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "in_proj_qkv", "out_proj"],
    ))
    params = [p for p in policy.parameters() if p.requires_grad]
    optimizer = torch.optim.AdamW(params, lr=1e-5, weight_decay=0.0)
    prefix_stats = fit_completions(policy, shared, optimizer=optimizer)
    policy.save_pretrained(args.output / "prefix")
    # Identical seeds alone do not guarantee identical GPU gradients.
    prefix = [p.detach().clone() for p in params]
    moments = deepcopy(optimizer.state_dict())
    cpu_rng, gpu_rng = torch.get_rng_state(), torch.cuda.get_rng_state()
    for arm, encoded in datasets.items():
        with torch.no_grad():
            for param, value in zip(params, prefix, strict=True):
                param.copy_(value)
        optimizer.load_state_dict(deepcopy(moments))
        torch.set_rng_state(cpu_rng)
        torch.cuda.set_rng_state(gpu_rng)
        stats = prefix_stats + fit_completions(policy, encoded[-1:], optimizer=optimizer)
        if not all(torch.isfinite(p).all().item() for p in params):
            raise RuntimeError("Invalid adapter")
        folder = args.output / arm
        policy.save_pretrained(folder / "adapter")
        summary = dict(arm=arm, seed=42, updates=stats, tasks=[c["id"] for c, _ in pairs[arm]],
                       learning_rate=1e-5, peak_gib=torch.cuda.max_memory_allocated() / 2**30,
                       dataset_sha256=hashlib.sha256(json.dumps(encoded).encode()).hexdigest())
        (folder / "report.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(arm, len(stats), "steps", sum(s["supervised_tokens"] for s in stats), "labels")


if __name__ == "__main__":
    main()
