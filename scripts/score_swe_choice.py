"""Offline scoring only after all four fixed first-read arms have been persisted."""

import argparse
import json
from pathlib import Path

from scripts.audit_contracts import paired
from scripts.score_swe_read import score_call, summarize, targets
from scripts.swe_path_choice import RANKINGS, panels
from scripts.swe_path_retrieval import remaining
from scripts.swe_read_probe import digest, sources, write


def load_reports(views, results, checksum):
    reports = {}
    for model in ("M0", "R8"):
        for arm, tasks in views.items():
            name = model+"-"+arm
            r = json.loads((results/f"{name}.json").read_text("utf-8"))
            if ((r["model"], r["arm"], r["sha256"]) != (model, arm, checksum)
                    or [x["id"] for x in r["rows"]] != [t["id"] for t in tasks]):
                raise ValueError("Unexpected first-read report")
            reports[name] = r

    return reports


def score(data, rankings, results, archives):
    views = panels(data, rankings)
    reports = load_reports(views, results, RANKINGS)
    changed = []
    for i, (task, ref) in enumerate(zip(views["bm25"], remaining(data, "patch"), strict=True)):
        sha = ref["base_commit"]
        archive = archives/f"{sha}.tgz"
        if (ref["instance_id"], sha, digest(archive)) != (task["id"], task["sha"], task["archive"]):
            raise ValueError("Unexpected source")
        files = sources(archive, sha)
        expected = targets(ref["patch"])
        if task["candidates"] != views["literal"][i]["candidates"]:
            changed.append(task["id"])
        for r in reports.values():
            score_call(r["rows"][i], views[r["arm"]][i], files, expected)

    def hits(key):
        return {row["id"]: row["hit"] for row in reports[key]["rows"]}

    comparisons = [("M0-bm25", "M0-literal"), ("R8-bm25", "R8-literal"),
                   ("M0-bm25", "R8-bm25"), ("M0-literal", "R8-literal")]
    return dict(arms={k: dict(summarize(r["rows"]), seconds=r["seconds"]) for k, r in reports.items()},
                changed=changed, changed_hits={k: sum(hits(k)[i] for i in changed) for k in reports},
                paired={a+" to "+b: paired(hits(a), hits(b)) for a, b in comparisons})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("data", "rankings", "results", "archives", "output"):
        parser.add_argument("--"+key, type=Path, required=True)
    args = parser.parse_args()
    write(args.output, score(args.data, args.rankings, args.results, args.archives))
