"""Check saved single-read candidates on train only. No reference-derived completions."""

import argparse
import json
from pathlib import Path

from scripts.audit_contracts import paired
from scripts.gym_read_probe import subset
from scripts.score_swe_choice import load_reports
from scripts.score_swe_read import score_call, summarize, targets
from scripts.swe_read_probe import digest, sources, write


def score(data, archives, tasks_path, results):
    tasks = json.loads(tasks_path.read_text("utf-8"))
    reports = load_reports({"paths": tasks, "lines": tasks}, results, digest(tasks_path))
    single = set()
    reachable = set()
    for i, (task, ref) in enumerate(zip(tasks, subset(data, "patch"), strict=True)):
        sha = ref["base_commit"]
        archive = archives/f"{sha}.tgz"
        if (task["id"], task["repo"], task["sha"], task["archive"]) != (
                ref["instance_id"], ref["repo"], sha, digest(archive)):
            raise ValueError("Training snapshot mismatch")
        files = sources(archive, sha)
        paths = {c["path"] for c in task["candidates"]}
        if len(paths) != 8 or len(task["candidates"]) != 8 or not paths <= files.keys():
            raise ValueError("Unexpected candidate panel")
        expected = targets(ref["patch"])
        if len(expected) == 1:
            single.add(task["id"])
        if paths & expected:
            reachable.add(task["id"])
        for report in reports.values():
            score_call(report["rows"][i], task, files, expected)

    def hits(name):
        return {row["id"]: row["hit"] for row in reports[name]["rows"]}

    comparisons = {}
    recovered = {}
    for model in ("M0", "R8"):
        diff = paired(hits(model+"-paths"), hits(model+"-lines"))
        comparisons[model] = diff
        for row in reports[model+"-lines"]["rows"]:
            if row["id"] in single and row["id"] in diff["wins"] and not row["truncated"]:
                recovered.setdefault(row["id"], []).append(model)
    return dict(arms={k: dict(summarize(r["rows"]), seconds=r["seconds"]) for k, r in reports.items()},
                paired=comparisons, reachable=len(reachable), single=len(single), candidates=recovered,
                repositories=sorted({t["repo"] for t in tasks if t["id"] in recovered}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("data", "archives", "tasks", "results", "output"):
        parser.add_argument("--"+key, type=Path, required=True)
    args = parser.parse_args()
    write(args.output, score(args.data, args.archives, args.tasks, args.results))
