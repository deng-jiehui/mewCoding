"""CPU-only replay of matched retries. Never export guidance or test cases."""

import argparse
import json
from collections import Counter
from pathlib import Path

from mewcode.training.workspace import passes, step
from scripts.retry_workspace import ARMS, DIAGNOSTICS, PROCEDURE, SEEDS, diagnose, failures, replay


def clean_fix(case, turns, probe):
    """Require one direct, verified edit from the original (unhinted) workspace."""
    if any(t["truncated"] or t["status"] not in ("applied", "done") for t in turns):
        return None
    actions = [t["text"] for t in turns if t["status"] == "applied"]
    if len(actions) != 1 or any(h in actions[0] for h in [PROCEDURE, *DIAGNOSTICS.values()]):
        return None
    status, files = step(case["files"], actions[0])
    if status != "applied" or not passes(files, case["checks"]) or diagnose(files, probe):
        return None
    return dict(id=case["id"], issue=case["issue"], output=actions[0])


def audit_arm(chosen, probes, folder, model, arm):
    counts = Counter()
    errors = Counter()
    solved = set()
    fixes = {}
    for seed in SEEDS:
        path = folder / f"{model}-{seed}-{arm}.json"
        report = json.loads(path.read_text("utf-8"))
        if (report["model"], report["arm"], report["seed"], report["train_sha256"]) != (
            model, arm, seed, probes["train_sha256"]
        ):
            raise ValueError("Mismatched retry run")
        for (case, _), row in zip(chosen, report["rows"], strict=True):
            probe = probes["cases"][case["id"]]
            files = replay(case, row)
            error = diagnose(files, probe)
            if error != row["probe_error"]:
                raise ValueError("Probe replay mismatch")
            counts["attempts"] += 1
            for turn in row["turns"]:
                if not 1 <= turn["outputs"] <= 160 or turn["inputs"] + 160 > 2048:
                    raise ValueError("Unexpected generation budget")
                counts["turns"] += 1
                for key in ("inputs", "outputs", "truncated"):
                    counts[key] += turn[key]
            ok = row["passed"] and error is None
            counts["passed"] += ok
            if not ok:
                errors[error or "grading_only"] += 1
                continue
            solved.add(case["id"])
            fix = clean_fix(case, row["turns"], probe)
            if fix:
                fixes.setdefault(case["id"], fix)
    return dict(counts=dict(counts), errors=dict(errors), solved=sorted(solved),
                clean=sorted(fixes)), fixes


def compare(chosen, probes, folder, model):
    summary = {}
    clean = {}
    for arm in ARMS:
        summary[arm], clean[arm] = audit_arm(chosen, probes, folder, model, arm)
    seen = set(summary["plain"]["solved"])
    novel = {}
    for arm in ("feedback", "guided"):
        ids = sorted(set(clean[arm]) - seen)
        summary[arm]["additional_clean"] = ids
        for key in ids:
            novel.setdefault(key, clean[arm][key])
    return summary, list(novel.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("train", "source", "probes", "results", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    source = json.loads(args.source.read_text("utf-8"))
    probes = json.loads(args.probes.read_text("utf-8"))
    chosen = failures(args.train, source, probes)
    summary = {}
    novel = {}
    for model in ("M0", "M1"):
        summary[model], novel[model] = compare(chosen, probes, args.results, model)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    for model, fixes in novel.items():
        if fixes:
            (args.output / f"{model}-candidates.json").write_text(
                json.dumps(fixes, indent=2, ensure_ascii=False), encoding="utf-8",
            )
        print(model, len(fixes), "additional verified training tasks")


if __name__ == "__main__":
    main()
