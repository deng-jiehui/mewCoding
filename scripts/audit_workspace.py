"""Check workspace splits and replay the base training trajectories on CPU."""

import argparse
import hashlib
import json
from collections import Counter
from math import comb
from pathlib import Path

from mewcode.training.workspace import MAX_ENUM_PATHS, first_step, load_cases, passes, recoveries, recovery_eligible, step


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


def verify_shared_turns(baseline, branch):
    """Check the exact saved H0 prefix and the scope of the intervention."""
    variant = branch["arm"][-2:]
    if (variant not in ("HF", "HR") or baseline["arm"] != branch["arm"][:-2] + "H0"
            or baseline["sha256"] != branch["sha256"]):
        raise ValueError("Expected matching observation arms")
    for original, result in zip(baseline["rows"], branch["rows"], strict=True):
        before, after = original["turns"], result["turns"]
        if original["id"] != result["id"] or not before:
            raise ValueError("Unexpected task order")
        if variant == "HF" and before[0]["status"] == "applied":
            valid = len(before) == len(after) == 2 and before[0] == after[0]
        elif variant == "HR" and recovery_eligible(before):
            valid = len(after) == 3 and before == after[:2]
        else:
            valid = before == after
        if not valid:
            raise ValueError("Unexpected change to shared turns")


def summarize(dev, report, digest):
    if report["split"] != "dev" or report["sha256"] != digest:
        raise ValueError("Mismatched development panel")
    totals = Counter()
    groups = Counter()
    for case, row in zip(dev, report["rows"], strict=True):
        turns = row["turns"]
        if row["id"] != case["id"] or not 1 <= len(turns) <= 3:
            raise ValueError("Invalid trajectory")
        extra = report["arm"].endswith("HR") and recovery_eligible(turns[:2])
        if (len(turns) == 3) != extra:
            raise ValueError("Unexpected recovery budget")
        if extra:
            totals["extra_turns"] += 1
            totals["extra_inputs"] += turns[2]["inputs"]
            totals["extra_outputs"] += turns[2]["outputs"]
        if report["arm"].endswith("HF") and turns[0]["status"] == "applied":
            totals["refreshed"] += 1
        files = case["files"]
        fallback = report["arm"].endswith("H1") and len(files) > MAX_ENUM_PATHS
        if fallback != row["fallback"]:
            raise ValueError("Inconsistent path fallback")
        totals["fallback"] += fallback
        for turn, action in enumerate(row["turns"]):
            if turn == 0:
                status, files = first_step(files, action["text"], allow_pair=report["arm"].endswith("HB"))
            else:
                status, files = step(files, action["text"])
            if status in ("applied_pair", "done") and turn != len(row["turns"]) - 1:
                raise ValueError("Action after completion")
            if status != action["status"]:
                raise ValueError("Tool replay mismatch")
            totals[status] += 1
            for key in ("inputs", "outputs", "truncated"):
                totals[key] += action[key]
        solved = passes(files, case["checks"])
        if solved != row["passed"]:
            raise ValueError("Score replay mismatch")
        rejected = row["turns"][0]["status"] not in ("done", "applied", "applied_pair")
        totals["first_rejected"] += rejected
        totals["rescued"] += rejected and solved
        totals["passed"] += solved
        groups[case["group"]] += solved
    return dict(arm=report["arm"], counts=dict(totals), groups=dict(groups))


def replay_pairs(dev, report, digest):
    """Offline diagnostic only. Do not reuse later turns after changing the state."""
    if not report["arm"].endswith("H0"):
        raise ValueError("Use a serial control")
    summarize(dev, report, digest)
    results = []
    for case, row in zip(dev, report["rows"], strict=True):
        action = row["turns"][0]
        if action["status"] != "invalid_call" or action["truncated"]:
            continue
        status, staged = first_step(case["files"], action["text"], allow_pair=True)
        if status == "applied_pair":
            results.append(dict(id=case["id"], original=row["passed"],
                                replayed=passes(staged, case["checks"])))
    return dict(arm=report["arm"], first_turn_pairs=results)


def paired(dev, digest, reference, candidate):
    """Count paired flips after replay. Exact two-sided McNemar on discordant tasks."""
    left = summarize(dev, reference, digest)
    right = summarize(dev, candidate, digest)
    wins, losses = [], []
    for old, new in zip(reference["rows"], candidate["rows"], strict=True):
        if old["passed"] != new["passed"]:
            (wins if new["passed"] else losses).append(new["id"])
    n = len(wins) + len(losses)
    tail = sum(comb(n, i) for i in range(min(len(wins), len(losses)) + 1))
    return dict(reference=left["arm"], candidate=right["arm"], tasks=len(dev),
                wins=wins, losses=losses, ties=len(dev) - n,
                delta=(len(wins) - len(losses)) / len(dev),
                exact_p=min(1.0, 2 * tail / 2**n) if n else None,
                token_delta={k: right["counts"][k] - left["counts"][k]
                             for k in ("inputs", "outputs")})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--train", type=Path, required=True)
    parser.add_argument("--dev", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--panel", type=Path)
    analysis = parser.add_mutually_exclusive_group()
    analysis.add_argument("--compare", nargs=2, metavar=("REFERENCE", "CANDIDATE"))
    analysis.add_argument("--replay-pairs", action="store_true")
    args = parser.parse_args()
    if (args.compare or args.replay_pairs) and not args.panel:
        parser.error("Comparison and replay require --panel")
    train = load_cases(args.train, "train")
    dev = load_cases(args.dev, "dev")
    check_splits(train, dev)
    if args.report:
        digest = hashlib.sha256(args.train.read_bytes()).hexdigest()
        print(json.dumps(audit(train, json.loads(args.report.read_text("utf-8")), digest)))
    if args.panel:
        digest = hashlib.sha256(args.dev.read_bytes()).hexdigest()
        reports = {}
        for path in sorted(args.panel.glob("M?H?.json")):
            report = json.loads(path.read_text("utf-8"))
            if report["arm"] != path.stem:
                raise ValueError("Unexpected arm label")
            reports[path.stem] = report
        for arm, report in reports.items():
            if arm.endswith(("HF", "HR")):
                key = arm[:-2] + "H0"
                if key not in reports:
                    raise ValueError("Missing serial baseline")
                verify_shared_turns(reports[key], report)
        if args.compare:
            if any(key not in reports for key in args.compare):
                parser.error("Missing comparison arm")
            print(json.dumps(paired(dev, digest, *(reports[key] for key in args.compare))))
        elif args.replay_pairs:
            for arm, report in reports.items():
                if arm.endswith("H0"):
                    print(json.dumps(replay_pairs(dev, report, digest)))
        else:
            for report in reports.values():
                print(json.dumps(summarize(dev, report, digest)))


if __name__ == "__main__":
    main()
