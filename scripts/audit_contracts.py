"""Replay paired config trials and compare fixed BFCL native slices offline."""

import argparse
import hashlib
import json
from math import comb
from pathlib import Path

from scripts.eval_contracts import load_cases, replay
from scripts.eval_protocol import classify


def lower(count, total):
    """One-sided 98.75% Clopper-Pearson bound, for small paired panels."""
    if count == 0:
        return 0.0
    lo, hi = 0.0, 1.0
    for _ in range(60):
        p = (lo + hi) / 2
        tail = sum(comb(total, i) * p**i * (1-p)**(total-i) for i in range(count, total+1))
        if tail < 0.0125:
            lo = p
        else:
            hi = p
    return lo


def paired(before, after):
    if not before or before.keys() != after.keys():
        raise ValueError("Unpaired tasks")
    n = len(before)
    wins = sorted(k for k in before if after[k] and not before[k])
    losses = sorted(k for k in before if before[k] and not after[k])
    w, l = len(wins), len(losses)
    # Simultaneous 97.5% intervals for P(win) and P(loss), Bonferroni.
    bounds = [lower(w, n) + lower(n-l, n) - 1, 1 - lower(n-w, n) - lower(l, n)]
    return dict(n=n, before=sum(before.values()), after=sum(after.values()),
                wins=wins, losses=losses, delta=(w-l)/n, ci95=bounds)


def scores(paths):
    result = {}
    for path in paths:
        for line in path.read_text("utf-8").splitlines():
            row = json.loads(line)
            if row["arm"] != "native":
                continue
            category = row["category"]
            start = {16: 0, 32: 16}[row["total"]]
            group = result.setdefault(category, {})
            ids = {f"{category}_{i}" for i in range(start, start+row["total"])}
            hits = set(row["passed"])
            if not hits <= ids or len(hits) != len(row["passed"]) or ids & group.keys():
                raise ValueError("Unexpected BFCL task IDs")
            group.update({k: k in hits for k in ids})
    if set(result) != {"simple_python", "parallel"}:
        raise ValueError("Missing BFCL category")
    return result


def audit(cases, digest, folder, split):
    by_arm = {}
    for arm in ("M0H0", "M0H1", "R8H0", "R8H1"):
        data = json.loads((folder / f"{arm}.json").read_text("utf-8"))
        if (data["arm"], data["sha256"], data["split"]) != (arm, digest, split):
            raise ValueError("Unexpected trial")
        rows = {}
        for c, row in zip(cases, data["rows"], strict=True):
            if (row["id"], row["group"]) != (c["id"], c["group"]):
                raise ValueError("Mismatched case")
            if replay(c, row["turns"]) != row["passed"]:
                raise ValueError("Score mismatch")
            if arm.endswith("H1") and c["mode"] == "batch" and row != by_arm[arm[:2]+"H0"][c["id"]]:
                raise ValueError("Batch arm changed")
            rows[c["id"]] = row
        by_arm[arm] = rows
        actions = [a for r in rows.values() for a in r["turns"]]
        print(json.dumps(dict(arm=arm, inputs=sum(a["inputs"] for a in actions),
                              outputs=sum(a["outputs"] for a in actions),
                              truncated=sum(a["truncated"] for a in actions),
                              readonly=sum(a["status"] == "readonly" for a in actions),
                              invalid=[classify(a) for a in actions if a["status"] == "invalid_call"],
                              seconds=sum(data["seconds"].values()))))
    for a, b in (("M0H0", "R8H0"), ("M0H1", "R8H1"), ("M0H0", "M0H1"), ("R8H0", "R8H1")):
        for group in ("serial", "batch", "single", "deny", "request"):
            pair = []
            for arm in (a, b):
                passed = {}
                for c in cases:
                    if group == "request" or c["group"] == group:
                        key = c["issue"] if group == "request" else c["id"]
                        passed[key] = passed.get(key, True) and by_arm[arm][c["id"]]["passed"]
                pair.append(passed)
            print(json.dumps(dict(arms=[a, b], group=group, **paired(*pair))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    config = modes.add_parser("config")
    config.add_argument("--cases", type=Path, required=True)
    config.add_argument("--split", choices=["train", "dev"], required=True)
    config.add_argument("--results", type=Path, required=True)
    bfcl = modes.add_parser("bfcl")
    for name in ("before", "after"):
        bfcl.add_argument("--"+name, type=Path, nargs="+", required=True)
    args = parser.parse_args()
    if args.mode == "config":
        audit(load_cases(args.cases, args.split), hashlib.sha256(args.cases.read_bytes()).hexdigest(),
              args.results, args.split)
    else:
        left, right = scores(args.before), scores(args.after)
        for category in left:
            print(json.dumps(dict(category=category, **paired(left[category], right[category]))))


if __name__ == "__main__":
    main()
