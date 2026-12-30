"""Read-only evaluation of a previously frozen pair of top-eight retrieval lists."""

import argparse
import json
import tarfile
from collections import Counter
from pathlib import Path

from scripts.score_swe_coverage import classify, coverage
from scripts.swe_path_retrieval import LIMIT, remaining
from scripts.swe_read_probe import digest, sources, write


def summarize(rows, indexed_only):
    scores = {}
    covered = {}
    for name in ("bm25", "literal"):
        stats = Counter()
        covered[name] = set()
        for r in rows:
            targets = {p for p, kind in r["reference"].items() if not indexed_only or kind == "indexed"}
            if not targets:
                continue
            metrics = coverage(r[name], targets, LIMIT)
            stats.update(metrics)
            stats["n"] += 1
            if metrics["complete"]:
                covered[name].add(r["id"])
        if stats["n"]:
            stats["micro"] = stats["hits"]/stats["total"]
            stats["macro"] = stats.pop("recall")/stats["n"]
        scores[name] = dict(stats)
    scores["gains"] = sorted(covered["literal"] - covered["bm25"])
    scores["losses"] = sorted(covered["bm25"] - covered["literal"])
    return scores


def score(data, folder, results, checksum):
    if digest(results) != checksum:
        raise ValueError("Prediction digest mismatch")
    rows = json.loads(results.read_text("utf-8"))
    if len(rows) != 15:
        raise ValueError("Incomplete predictions")
    for row, ref in zip(rows, remaining(data, "patch"), strict=True):
        sha = ref["base_commit"]
        archive = folder/f"{sha}.tgz"
        if (row["id"], row["sha"], row["archive"]) != (ref["instance_id"], sha, digest(archive)):
            raise ValueError("Wrong prediction or source archive")
        files = sources(archive, sha)
        for key in ("bm25", "literal"):
            if (len(row[key]) != LIMIT or len(set(row[key])) != LIMIT
                    or not set(row[key]) <= files.keys()):
                raise ValueError("Invalid retrieval list")
        with tarfile.open(archive, "r:gz") as tar:
            snapshot = {m.name.partition("/")[2] for m in tar if not m.isdir()}
        row["reference"] = classify(ref["patch"], snapshot, files)
    groups = dict(all=rows, single=[r for r in rows if len(r["reference"]) == 1],
                  multi=[r for r in rows if len(r["reference"]) > 1],
                  filename=[r for r in rows if r["hint"]], no_filename=[r for r in rows if not r["hint"]])
    return dict(primary={k: summarize(v, False) for k, v in groups.items()},
                indexed_only={k: summarize(v, True) for k, v in groups.items()},
                counts=dict(Counter(kind for r in rows for kind in r["reference"].values())),
                sha256=checksum)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("data", "archives", "results", "output"):
        parser.add_argument("--"+field, type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    write(args.output, score(args.data, args.archives, args.results, args.sha256))
