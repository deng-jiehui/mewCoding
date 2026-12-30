"""Replay permission routing trials or estimate rule outcomes on pinned train logs."""

import argparse
import json
from pathlib import Path

from scripts.check_permission_order import TRAIN_SHA
from scripts.permission_routing import ARMS, digest, evaluate, load, rule, views


def replay_rule(cases, direct):
    if direct["arm"] != "direct" or direct["sha256"] != TRAIN_SHA:
        raise ValueError("Wrong training reference")
    traces = []
    for i, (v, row) in enumerate(zip(views(cases), direct["rows"], strict=True)):
        allowed = rule(v, trusted=True) == "ALLOW"
        if row["id"] != cases[i//2]["id"] or row["mode"] != ("allowed" if allowed else "denied"):
            raise ValueError("Mismatched training trace")
        edit = row["action"] if allowed else None
        if edit and (edit["truncated"] or edit["outputs"] > 128):
            raise ValueError("Cannot reuse under the edit budget")
        traces.append(dict(first=None, edit=edit))
    return evaluate(cases, traces, "rule")


def verify(cases, report, expected):
    check = evaluate(cases, [r["trace"] for r in report["rows"]], expected)
    if any(report[k] != v for k, v in check.items()):
        raise ValueError("Replay mismatch")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--train-replay", action="store_true")
    args = parser.parse_args()
    cases = load(args.cases, "train" if args.train_replay else "dev")
    panel = digest(args.cases)
    for model in ("M0", "R8"):
        arms = ("direct",) if args.train_replay else ARMS
        for arm in arms:
            report = json.loads((args.results / f"{model}-{arm}.json").read_text("utf-8"))
            if report["model"] != model or report["sha256"] != panel:
                raise ValueError("Unexpected model or panel")
            if args.train_replay:
                report = replay_rule(cases, report)
                label = "offline_train_rule"
            else:
                verify(cases, report, arm)
                label = arm
            print(json.dumps(dict(model=model, arm=label, requests=len(cases),
                                  seconds=report.get("seconds"), **report["metrics"])))


if __name__ == "__main__":
    main()
