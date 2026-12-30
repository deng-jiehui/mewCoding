"""Reapply serial tool calls, including all negative and truncated outcomes."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from mewcode.training.workspace import load_cases, passes, step
from scripts.eval_protocol import classify, structured


def summarize(cases, report, base):
    arm = report["arm"][-2:]
    counts = Counter()
    wins, losses = [], []
    for case, row, ref in zip(cases, report["rows"], base["rows"], strict=True):
        turns = row["turns"]
        if not turns or row["id"] != case["id"] or ref["id"] != row["id"]:
            raise ValueError("Task order mismatch")
        if len(turns) != (1 if turns[0]["status"] == "done" else 2):
            raise ValueError("Wrong generation budget")
        if arm in ("HE", "HN") and turns[0] != ref["turns"][0]:
            raise ValueError("First response changed")
        if arm == "HN" and row["native"] != bool(structured(turns[0]["text"])):
            raise ValueError("Inconsistent native tool history")
        files = case["files"]
        for turn in turns:
            if not 1 <= turn["outputs"] <= 160 or turn["inputs"] + 160 > 2048:
                raise ValueError("Unexpected token count")
            if turn["truncated"] and turn["text"]:
                raise ValueError("Partial tool call must not be replayed")
            status, files = step(files, turn["text"])
            if status != turn["status"]:
                raise ValueError("Replay mismatch")
            counts[classify(turn)] += 1
            counts["inputs"] += turn["inputs"]
            counts["outputs"] += turn["outputs"]
            counts["applied"] += status == "applied"
            counts["invalid"] += status == "invalid_call"
        ok = passes(files, case["checks"])
        if ok != row["passed"]:
            raise ValueError("Score mismatch")
        counts["passed"] += ok
        counts[case["group"] + "_passed"] += ok
        if ok != ref["passed"]:
            (wins if ok else losses).append(row["id"])
    return dict(arm=report["arm"], counts=dict(counts), wins=wins, losses=losses)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--split", choices=["train", "dev"], required=True)
    parser.add_argument("--serial-pair", action="store_true", help="Only H0 and HC")
    parser.add_argument("--models", type=int, choices=[1, 2, 3], help="Expect M0, then M1, then MC")
    args = parser.parse_args()
    cases = load_cases(args.cases, args.split)
    digest = hashlib.sha256(args.cases.read_bytes()).hexdigest()
    count = args.models or (1 if args.split == "train" else 2 if args.serial_pair else 3)
    names = ["M0", "M1", "MC"][:count]
    for name in names:
        variants = ("H0", "HC") if args.serial_pair else ("H0", "HE", "HN", "HC")
        for variant in variants:
            arm = name + variant
            report = json.loads((args.results / f"{arm}.json").read_text("utf-8"))
            if report["arm"] != arm or report["sha256"] != digest or report["split"] != args.split:
                raise ValueError("Mismatched experiment")
            if variant == "H0":
                base = report
            print(json.dumps(summarize(cases, report, base)))


if __name__ == "__main__":
    main()
