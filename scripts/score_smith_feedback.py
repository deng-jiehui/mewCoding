"""Score two local function-level probes after locking the complete prediction set."""

import argparse
import json
from pathlib import Path

from scripts.smith_feedback import ARMS, MODELS, PUBLIC, TOOLS, apply, check, load, observe, write

REGRESSION = {"iscommentline": [" ;abc", "\t#x", "    ;"], "split_at": [[0, []], [2, [9, 8]], [4, [1]]]}
EXTRA = {"iscommentline": ["\t #note", " ;note  ", "#", ";", "[header]", "  a = 1 # text"],
         "split_at": [[0, [1]], [1, [2, 2]], [2, [4, 2, 9]], [3, [7, 8, 9, 0]],
                      [1, [0, -3, 2, 1]], [2, [5, 5, 5, 5]]]}
GROUPS = {"public": PUBLIC, "regression": REGRESSION, "extra": EXTRA}


def assess(task, source, *, guards=False):
    counts = {}
    for key, group in GROUPS.items():
        samples = group[task.name]
        failures = check(task, source, samples, guards=guards)
        counts[key] = None if failures is None else len(samples)-len(failures)
    passed = source != task.original and all(counts[k] == len(g[task.name]) for k, g in GROUPS.items())
    return dict(counts, passed=passed)


def preflight(root):
    report = {}
    for t in load(root):
        public = PUBLIC[t.name]
        regressions = REGRESSION[t.name]
        errors = check(t, t.original, public)
        if not errors or check(t, t.original, regressions) != []:
            raise ValueError("Unconfirmed failing task or regressions")
        report[t.name] = dict(public_failed=len(errors), regression_passed=len(regressions))
    return report


def score(root, predictions, *, guards=False, changes=None):
    arms = ARMS if changes is None else (*ARMS, "changes")
    saved = {}
    for m in MODELS:
        for tool in TOOLS:
            for branch in ("first", *arms):
                key = f"{m}-{tool}-{branch}"
                folder = changes if branch == "changes" else predictions
                row = json.loads((folder/f"{key}.json").read_text("utf-8"))
                if "reused" in row:
                    base = f"{m}-{tool}-feedback"
                    if branch != "changes" or row != dict(saved[base], key=key, reused=base):
                        raise ValueError("Unexpected replay")
                if row["key"] != key:
                    raise ValueError("Unexpected run")
                saved[key] = row
    tasks = load(root)
    for batch in saved.values():
        if set(batch["actions"]) != {t.name for t in tasks}:
            raise ValueError("Incomplete batch")
        for a in batch["actions"].values():
            if (not 1 <= a["outputs"] <= 320 or not 0 < a["inputs"] <= 1728
                    or (a["truncated"] and (a["text"] or a["outputs"] != 320))):
                raise ValueError("Budget or truncation mismatch")

    reports = {}
    unique = set()
    extra_wins = set()
    extra_losses = set()
    for model in MODELS:
        for tool in TOOLS:
            key = f"{model}-{tool}"
            first = saved[key+"-first"]["actions"]
            paired = {}
            for task in tasks:
                name = task.name
                status, current = apply(task, task.original, first[name], tool)
                before = assess(task, current, guards=guards)
                row = dict(first=before)
                for arm in arms:
                    batch = saved[key+"-"+arm]
                    if batch["observations"][name] != observe(task, current, status, arm):
                        raise ValueError("Feedback mismatch")
                    second = batch["actions"][name]
                    last, final = apply(task, current, second, tool)
                    outcome = assess(task, final, guards=guards)
                    row[arm] = dict(final=outcome, status=[status, last],
                                    regressed=before["passed"] and not outcome["passed"],
                                    **{k: first[name][k]+second[k] for k in ("inputs", "outputs", "truncated")})
                row["feedback_only"] = (not before["passed"] and not row["status"]["final"]["passed"]
                                        and row["feedback"]["final"]["passed"])
                if row["feedback_only"]:
                    unique.add(name)
                if changes is not None:
                    controls = [row[a]["final"]["passed"] for a in ARMS]
                    passed = row["changes"]["final"]["passed"]
                    if passed and not before["passed"] and not any(controls):
                        extra_wins.add(name)
                    if not passed and (before["passed"] or any(controls)):
                        extra_losses.add(name)
                paired[name] = row
            reports[key] = paired
    result = dict(reports=reports, feedback_only_tasks=sorted(unique),
                  batch_seconds={k: r["seconds"] for k, r in saved.items()})
    if changes is not None:
        result.update(changes_only_tasks=sorted(extra_wins), changes_losses=sorted(extra_losses),
                      reused_batches=sorted(k for k, r in saved.items() if "reused" in r))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--predictions", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--guards", action="store_true")
    parser.add_argument("--changes", type=Path)
    args = parser.parse_args()
    if args.changes and not args.predictions:
        parser.error("--changes requires --predictions")
    result = (score(args.root, args.predictions, guards=args.guards, changes=args.changes)
              if args.predictions else preflight(args.root))
    write(args.output, result)
