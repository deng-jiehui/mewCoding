"""Offline scoring of first-file selections after all four prediction files are frozen."""

import argparse
import hashlib
import json
import re
from pathlib import Path

from scripts.swe_read_probe import IDS, FRESH, PRIOR, digest, metadata, selection, sources


def targets(patch):
    """Count touched paths including non-Python files. Never apply the reference patch."""
    paths = set(re.findall(r"^diff --git a/(.+?) b/", patch, re.MULTILINE))
    if not paths:
        raise ValueError("Missing reference paths")
    return paths


def summarize(rows):
    selected = [r for r in rows if r["path"] is not None]
    return dict(n=len(rows), valid=len(selected), hit=sum(r["hit"] for r in selected),
                truncated=sum(r["truncated"] for r in rows),
                inputs=sum(r["inputs"] for r in rows), outputs=sum(r["outputs"] for r in rows),
                misses=[r["id"] for r in rows if not r["hit"]],
                reads={r["id"]: r["read_digest"] for r in selected})


def score_call(row, task, files, expected):
    a = row["action"]
    path = selection(a["text"], task["candidates"])
    if (path != row["path"] or not 1 <= a["outputs"] <= 96 or
            (a["truncated"] and (a["text"] or a["outputs"] != 96))):
        raise ValueError("Malformed prediction")
    if path is not None:
        # Bounded read in a virtual source tree, no filesystem dispatch.
        content = files[path][:4096]
        row["read_digest"] = hashlib.sha256(content.encode()).hexdigest()
    row.update(hit=path in expected, **{k: a[k] for k in ("inputs", "outputs", "truncated")})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("tasks", "data", "archives", "results"):
        parser.add_argument("--"+key, type=Path, required=True)
    args = parser.parse_args()
    tasks = json.loads(args.tasks.read_text("utf-8"))
    if [t["id"] for t in tasks] != list(IDS):
        raise ValueError("Wrong task cohort")
    reports = {}
    for model in ["M0", "R8"]:
        for arm in ["paths", "lines"]:
            name = model+"-"+arm
            r = json.loads((args.results/f"{name}.json").read_text("utf-8"))
            if (r["model"], r["arm"], r["sha256"]) != (model, arm, digest(args.tasks)):
                raise ValueError("Mismatched run")
            if [x["id"] for x in r["rows"]] != list(IDS):
                raise ValueError("Mismatched predictions")
            reports[name] = r
    gold = metadata(args.data, ["base_commit", "patch"])
    for i, (task, ref) in enumerate(zip(tasks, gold, strict=True)):
        sha = ref["base_commit"]
        archive = args.archives/f"{sha}.tgz"
        if task["sha"] != sha or task["archive"] != digest(archive):
            raise ValueError("Revision changed")
        files = sources(archive, sha)
        expected = targets(ref["patch"])
        candidates = [c["path"] for c in task["candidates"]]
        task["top1"] = candidates[0] in expected
        task["top8"] = bool(set(candidates) & expected)
        for r in reports.values():
            row = r["rows"][i]
            score_call(row, task, files, expected)
    for cohort, ids in [("fresh", FRESH), ("prior", PRIOR), ("all", IDS)]:
        group = [t for t in tasks if t["id"] in ids]
        stats = {name: summarize([r for r in report["rows"] if r["id"] in ids])
                 for name, report in reports.items()}
        print(json.dumps(dict(cohort=cohort, n=len(group),
                              bm25_top1=sum(t["top1"] for t in group),
                              bm25_top8=sum(t["top8"] for t in group), reports=stats)))


if __name__ == "__main__":
    main()
