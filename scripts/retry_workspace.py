"""Paired retries on frozen semantic failures in a training workspace only."""

import argparse
import hashlib
import json
from pathlib import Path

from mewcode.training.workspace import load_cases, passes, step
from scripts.eval_workspace import rollout

ARMS = ("plain", "feedback", "guided")
SEEDS = (701, 702, 703, 704, 705)
PROCEDURE = (
    "先核对任务要求的最终行为，手算一个例子检查修改前后的差异。"
    "区分目标状态和增量，确认修改范围，检查其余行为不变。满足要求后停止。"
)
DIAGNOSTICS = {
    "behavior": "上次尝试的功能测试未通过，目标行为与需求不符。",
    "regression": "上次尝试的回归测试未通过，原本应保持的行为发生变化。",
    "both": "上次尝试的功能测试和回归测试均未通过。",
}


def replay(case, row):
    if row["id"] != case["id"] or len(row["turns"]) not in (1, 2):
        raise ValueError("Unexpected trajectory")
    files = case["files"]
    for i, action in enumerate(row["turns"]):
        status, files = step(files, action["text"])
        if status != action["status"] or (status == "done" and i + 1 != len(row["turns"])):
            raise ValueError("Invalid tool trace")
    if passes(files, case["checks"]) != row["passed"]:
        raise ValueError("Incorrect outcome")
    return files


def diagnose(files, probe):
    goal = passes({p: files[p] for p in probe["goal"]}, probe["goal"])
    keep = passes({p: files[p] for p in probe["keep"]}, probe["keep"])
    if goal and keep:
        return None
    return ("regression" if goal else "behavior") if goal or keep else "both"


def failures(train, source, probes):
    cases = load_cases(train, "train")
    digest = hashlib.sha256(train.read_bytes()).hexdigest()
    if source["split"] != "train" or source["arm"] != "M0H0" or source["sha256"] != digest:
        raise ValueError("Expected a matching train-only base rollout")
    if probes["train_sha256"] != digest:
        raise ValueError("Probe set does not match training split")
    chosen = []
    for case, row in zip(cases, source["rows"], strict=True):
        files = replay(case, row)
        if row["passed"] or any(t["status"] not in ("done", "applied") or t["truncated"]
                                for t in row["turns"]):
            continue
        probe = probes["cases"][case["id"]]
        goal, keep = set(probe["goal"]), set(probe["keep"])
        if not goal or not keep or goal & keep or goal | keep != set(files):
            raise ValueError("Incomplete functional probes")
        for path, check in {**probe["goal"], **probe["keep"]}.items():
            inputs = {x for x, _ in case["checks"][path]["tests"]}
            if not check["tests"] or any(x in inputs for x, _ in check["tests"]):
                raise ValueError("Probe inputs must be separate from grading inputs")
        error = diagnose(files, probe)
        if not error:
            raise ValueError("Failure was not reproduced")
        chosen.append((case, error))
    if not chosen or {c["id"] for c, _ in chosen} != set(probes["cases"]):
        raise ValueError("Expected exactly the frozen semantic failures")
    return chosen


def retry_case(case, error, arm):
    if arm not in ARMS:
        raise ValueError(arm)
    issue = case["issue"]
    if arm != "plain":
        issue += "\n" + DIAGNOSTICS[error]
    if arm == "guided":
        issue += "\n" + PROCEDURE
    return {**case, "issue": issue}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("train", "source", "probes", "model", "adapter", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    source = json.loads(args.source.read_text("utf-8"))
    probes = json.loads(args.probes.read_text("utf-8"))
    chosen = failures(args.train, source, probes)
    import torch
    from peft import PeftModel
    from transformers import AutoTokenizer, Qwen3_5ForCausalLM, set_seed

    args.output.mkdir(parents=True, exist_ok=False)
    tok = AutoTokenizer.from_pretrained(args.model, local_files_only=True, padding_side="left")
    set_seed(42)
    model = Qwen3_5ForCausalLM.from_pretrained(
        args.model, local_files_only=True, dtype=torch.bfloat16, device_map={"": 0},
    ).eval()
    for name in ("M0", "M1"):
        if name == "M1":
            model = PeftModel.from_pretrained(model, args.adapter, local_files_only=True).eval()
        for seed in SEEDS:
            for arm in ARMS:
                set_seed(seed)
                cases = [retry_case(c, error, arm) for c, error in chosen]
                rows = rollout(model, tok, cases, False, sampling=True)
                for (case, _), row in zip(chosen, rows, strict=True):
                    state = replay(case, row)
                    row["probe_error"] = diagnose(state, probes["cases"][case["id"]])
                out = dict(model=name, arm=arm, seed=seed, train_sha256=source["sha256"], rows=rows)
                path = args.output / f"{name}-{seed}-{arm}.json"
                path.write_text(json.dumps(out, indent=2), encoding="utf-8")
                print(name, seed, arm, sum(r["passed"] for r in rows), len(rows), flush=True)


if __name__ == "__main__":
    main()
