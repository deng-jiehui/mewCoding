"""Retrospective file coverage. References never enter candidate generation."""

import argparse
import hashlib
import json
import re
import tarfile
from collections import Counter
from pathlib import Path

from scripts.swe_lexical import PANEL
from scripts.swe_read_probe import FRESH, IDS, digest, metadata, selection, sources

K = (1, 3, 5, 8)
LEXICAL = "16dfa803c9a3e594f6af8fa500a8d2cbf46278ab0fa34c93cce2ae098b877a34"
PREDICTIONS = {
    "M0-lines": "2fe5ffe490d325df8bea011fa85c251a3c75196188ed7c12a29c97acd34c55bb",
    "M0-paths": "b5b5d51830720c2dba7f6fe00a72a0d9e2f37de3469b6a562db476990b7bdcc1",
    "R8-lines": "dc96ed081da9f9712a205ba37a2570ff5aefae70230fb5d904346980f88e7ef0",
    "R8-paths": "1f8eff251600d027b432571ef7d1e7845684ee2494b63eeee52f90a05ac21ad9",
}


def classify(patch, snapshot, indexed):
    """Use the original path for modifications, deletions and renames."""
    result = {}
    for part in re.split(r"(?m)^diff --git ", patch)[1:]:
        first = part.splitlines()[0]
        match = re.fullmatch(r"a/(.+?) b/(.+)", first)
        if not match:
            raise ValueError("Unsupported patch header")
        added = bool(re.search(r"(?m)^(new file mode |--- /dev/null$)", part))
        path = match[2] if added else match[1]
        if path in result:
            raise ValueError("Duplicate reference path")
        if added:
            label = "added"
        elif path not in snapshot:
            label = "missing"
        elif path not in indexed:
            label = "excluded"
        else:
            label = "indexed"
        result[path] = label
    if not result:
        raise ValueError("No reference changes")
    return result


def orders(paths, lexical, picks):
    result = {"bm25": paths}
    for name in ("lexical_paths", "lexical_lines"):
        if sorted(lexical[name]) != sorted(paths):
            raise ValueError("Candidate drift")
        result[name] = lexical[name]
    for name, pick in picks.items():
        if pick is not None and pick not in paths:
            raise ValueError("Selection outside panel")
        # Only slot 1 is a model prediction. Invalid calls spend this slot too.
        result[name] = ([pick] + [p for p in paths if p != pick])[:8]
    return result


def coverage(paths, targets, k):
    matched = len(set(paths[:k]) & targets)
    return dict(hits=matched, total=len(targets), any=int(matched > 0),
                complete=int(matched == len(targets)), recall=matched/len(targets))


def aggregate(rows, indexed_only=False):
    summary = {}
    for row in rows:
        targets = {p for p, kind in row["reference"].items() if not indexed_only or kind == "indexed"}
        if not targets:
            continue
        for name, order in row["orders"].items():
            for k in K:
                stats = summary.setdefault(f"{name}@{k}", Counter())
                stats.update(coverage(order, targets, k))
                stats["n"] += 1
    for stats in summary.values():
        stats["macro"] = stats.pop("recall") / stats["n"]
        stats["micro"] = stats["hits"] / stats["total"]
    return summary


def cohorts(rows):
    return {
        "all": rows,
        "fresh": [r for r in rows if r["id"] in FRESH],
        "prior": [r for r in rows if r["id"] not in FRESH],
        "single": [r for r in rows if len(r["reference"]) == 1],
        "multi": [r for r in rows if len(r["reference"]) > 1],
        "path": [r for r in rows if r["visible"]["path"]],
        "no_path": [r for r in rows if not r["visible"]["path"]],
        "file": [r for r in rows if r["visible"]["filename"]],
        "no_file": [r for r in rows if not r["visible"]["filename"]],
    }


def read_locked(path, expected):
    if digest(path) != expected:
        raise ValueError(f"Unexpected frozen input {path.name}")
    return json.loads(path.read_text("utf-8"))


def read_prediction(path, expected):
    # Replays can reproduce the exact actions but have different wall times.
    report = json.loads(path.read_text("utf-8"))
    report.pop("seconds")
    if hashlib.sha256(json.dumps(report, sort_keys=True).encode()).hexdigest() != expected:
        raise ValueError(f"Unexpected saved predictions {path.name}")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("tasks", "data", "archives", "results", "lexical", "output"):
        parser.add_argument("--"+key, type=Path, required=True)
    args = parser.parse_args()
    tasks = read_locked(args.tasks, PANEL)
    lexical = read_locked(args.lexical, LEXICAL)
    reports = {k: read_prediction(args.results/f"{k}.json", v) for k, v in PREDICTIONS.items()}
    rows = []
    for i, (t, lex) in enumerate(zip(tasks, lexical, strict=True)):
        if t["id"] != IDS[i] or t["id"] != lex["id"]:
            raise ValueError("Unexpected order")
        picks = {}
        for name, report in reports.items():
            pred = report["rows"][i]
            pick = selection(pred["action"]["text"], t["candidates"])
            if (pred["id"], pred["path"], report["sha256"]) != (t["id"], pick, PANEL):
                raise ValueError("Invalid saved action")
            picks[name] = pick
        ranked = orders([c["path"] for c in t["candidates"]], lex, picks)
        rows.append(dict(id=t["id"], visible=lex["visible"], full=lex["full"], orders=ranked))

    # Freeze all orders before reading any labels.
    for t, row, ref in zip(tasks, rows, metadata(args.data, ["base_commit", "patch"]), strict=True):
        sha = ref["base_commit"]
        archive = args.archives/f"{sha}.tgz"
        if sha != t["sha"] or digest(archive) != t["archive"]:
            raise ValueError("Unexpected snapshot")
        indexed = sources(archive, sha)
        with tarfile.open(archive, "r:gz") as tar:
            snapshot = {m.name.partition("/")[2] for m in tar if not m.isdir()}
        row["reference"] = classify(ref["patch"], snapshot, indexed)
    result = dict(rows=rows, counts=dict(Counter(k for r in rows for k in r["reference"].values())),
                  primary={k: aggregate(v) for k, v in cohorts(rows).items()},
                  indexed_only={k: aggregate(v, True) for k, v in cohorts(rows).items()})
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(result, f, indent=2)


if __name__ == "__main__":
    main()
