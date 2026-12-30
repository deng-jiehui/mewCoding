"""Score two local function-level probes after locking the complete prediction set."""

import argparse
import json
from pathlib import Path

from scripts.smith_feedback import ARMS, MODELS, PUBLIC, TOOLS, apply, check, load, observe, write

REGRESSION = {"__call__": [[2, 1], [2, 3], [9, 4]],
              "parse_rect": [[0, 0, 2, 2], [-1, -1, 5, 5], ["x", 0, 3, 4]],
              "iscommentline": [" ;abc", "\t#x", "    ;"], "split_at": [[0, []], [2, [9, 8]], [4, [1]]]}
EXTRA = {"__call__": [[1, 1], [2, 2], [7, 7], [12, 11], [9, 10], [5, 1]],
         "parse_rect": [[-1.25, 0, 3.5, 4], [7, 2, 0, -1], ["2.5", "-4", "7", "9"],
                        [0, 1, 2], [0, 1, 2, 3, 4], [1, 2, 1, 2]],
         "iscommentline": ["\t #note", " ;note  ", "#", ";", "[header]", "  a = 1 # text"],
         "split_at": [[0, [1]], [1, [2, 2]], [2, [4, 2, 9]], [3, [7, 8, 9, 0]],
                      [1, [0, -3, 2, 1]], [2, [5, 5, 5, 5]]]}
GROUPS = {"public": PUBLIC, "regression": REGRESSION, "extra": EXTRA}


def assess(task, source, *, guards=False):
    counts = {}
    for key, group in GROUPS.items():
        samples = group[task.name]
        failures = check(task, source, samples, guards=guards)
        counts[key] = None if failures is None else len(samples)-len(failures)
    if None in counts.values():
        verdict = "unverified"
    elif any(counts[k] < len(g[task.name]) for k, g in GROUPS.items()):
        verdict = "failed"
    else:
        verdict = "passed"
    return dict(counts, verdict=verdict, passed=source != task.original and verdict == "passed")


def correction(row, arm, controls):
    """Require observed failures on the edited first state and every control."""
    result = row[arm]
    if not result["final"]["passed"] or result["status"][1] != "applied":
        return "none"
    previous = [row["first"], *(row[k]["final"] for k in controls)]
    if any(v["verdict"] == "passed" for v in previous):
        return "none"
    if any(v["verdict"] == "unverified" for v in previous):
        return "unverified_to_pass"
    if (result["status"][0] != "applied"
            or any(row[k]["status"][1] not in ("applied", "done") for k in controls)):
        return "none"
    return "semantic" if all(v["verdict"] == "failed" for v in previous) else "none"


def preflight(root, *, numeric=False):
    report = {}
    for t in load(root, numeric=numeric):
        public = PUBLIC[t.name]
        regressions = REGRESSION[t.name]
        errors = check(t, t.original, public)
        if not errors or check(t, t.original, regressions) != []:
            raise ValueError("Unconfirmed failing task or regressions")
        report[t.name] = dict(public_failed=len(errors), regression_passed=len(regressions))
    return report


def score(root, predictions, *, guards=False, changes=None, numeric=False):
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
    tasks = load(root, numeric=numeric)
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
    uncertain = {a: set() for a in arms}
    verification_losses = set()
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
                                    lost_pass=before["passed"] and not outcome["passed"],
                                    regressed=before["passed"] and outcome["verdict"] == "failed",
                                    lost_verification=before["passed"] and outcome["verdict"] == "unverified",
                                    **{k: first[name][k]+second[k] for k in ("inputs", "outputs", "truncated")})
                    transition = correction(row, arm, arms[:arms.index(arm)])
                    row[arm]["transition"] = transition
                    if transition == "unverified_to_pass":
                        uncertain[arm].add(name)
                row["feedback_only"] = row["feedback"]["transition"] == "semantic"
                if row["feedback_only"]:
                    unique.add(name)
                if changes is not None:
                    controls = [row[a]["final"]["passed"] for a in ARMS]
                    if row["changes"]["transition"] == "semantic":
                        extra_wins.add(name)
                    if before["passed"] or any(controls):
                        verdict = row["changes"]["final"]["verdict"]
                        if verdict == "failed":
                            extra_losses.add(name)
                        if verdict == "unverified":
                            verification_losses.add(name)
                paired[name] = row
            reports[key] = paired
    result = dict(reports=reports, feedback_only_tasks=sorted(unique),
                  unverified_to_pass={k: sorted(v) for k, v in uncertain.items()},
                  batch_seconds={k: r["seconds"] for k, r in saved.items()})
    if changes is not None:
        result.update(changes_only_tasks=sorted(extra_wins), changes_losses=sorted(extra_losses),
                      changes_verification_losses=sorted(verification_losses),
                      reused_batches=sorted(k for k, r in saved.items() if "reused" in r))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--predictions", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--guards", action="store_true")
    parser.add_argument("--changes", type=Path)
    parser.add_argument("--numeric", action="store_true")
    args = parser.parse_args()
    if args.changes and not args.predictions:
        parser.error("--changes requires --predictions")
    result = (score(args.root, args.predictions, guards=args.guards, changes=args.changes, numeric=args.numeric)
              if args.predictions else preflight(args.root, numeric=args.numeric))
    write(args.output, result)
