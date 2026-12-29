"""Check workspace splits and replay the base training trajectories on CPU."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from mewcode.training.workspace import MAX_ENUM_PATHS, load_cases, passes, recoveries, step


def check_splits(train, dev):
    for key in (lambda c: [c["id"]], lambda c: [c["issue"]],
                lambda c: c["files"], lambda c: c["files"].values()):
        known = {value for c in train for value in key(c)}
        if any(value in known for c in dev for value in key(c)):
            raise ValueError("Overlapping workspace splits")


def audit(train, report, digest):
    items = recoveries(train, report, digest)
    operators = sorted({op for _, _, _, op in items})
    first = Counter(r["turns"][0]["status"] for r in report["rows"])
    return dict(first=dict(first), recovered=[c["id"] for c, _, _, _ in items],
                operators=operators, eligible=len(items) >= 4 and len(operators) >= 2)


def summarize(dev, report, digest):
    if report["split"] != "dev" or report["sha256"] != digest:
        raise ValueError("Mismatched development panel")
    totals = Counter()
    groups = Counter()
    for case, row in zip(dev, report["rows"], strict=True):
        if row["id"] != case["id"] or len(row["turns"]) not in (1, 2):
            raise ValueError("Invalid trajectory")
        files = case["files"]
        fallback = report["arm"].endswith("H1") and len(files) > MAX_ENUM_PATHS
        if fallback != row["fallback"]:
            raise ValueError("Inconsistent path fallback")
        totals["fallback"] += fallback
        for action in row["turns"]:
            status, files = step(files, action["text"])
            if status != action["status"]:
                raise ValueError("Tool replay mismatch")
            totals[status] += 1
            for key in ("inputs", "outputs", "truncated"):
                totals[key] += action[key]
        solved = passes(files, case["checks"])
        if solved != row["passed"]:
            raise ValueError("Score replay mismatch")
        rejected = row["turns"][0]["status"] not in ("done", "applied")
        totals["first_rejected"] += rejected
        totals["rescued"] += rejected and solved
        totals["passed"] += solved
        groups[case["group"]] += solved
    return dict(arm=report["arm"], counts=dict(totals), groups=dict(groups))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--train", type=Path, required=True)
    parser.add_argument("--dev", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--panel", type=Path)
    args = parser.parse_args()
    train = load_cases(args.train, "train")
    dev = load_cases(args.dev, "dev")
    check_splits(train, dev)
    if args.report:
        digest = hashlib.sha256(args.train.read_bytes()).hexdigest()
        print(json.dumps(audit(train, json.loads(args.report.read_text("utf-8")), digest)))
    if args.panel:
        digest = hashlib.sha256(args.dev.read_bytes()).hexdigest()
        for path in sorted(args.panel.glob("M?H?.json")):
            print(json.dumps(summarize(dev, json.loads(path.read_text("utf-8")), digest)))


if __name__ == "__main__":
    main()
