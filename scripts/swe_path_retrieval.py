"""Prospective fixed-K retrieval on remaining SWE-bench Lite dev instances only."""

import argparse
from pathlib import Path

from scripts.swe_lexical import FILE
from scripts.swe_read_probe import DEV, IDS, digest, ranked_paths, sources, write

LIMIT = 8


def promote(issue, paths):
    """Use only unambiguous longest path suffixes, never patch metadata."""
    chosen = set()
    for value in FILE.findall(issue):
        parts = value.replace("\\", "/").split("/")
        for i in range(len(parts)):
            suffix = "/".join(parts[i:])
            if "/" in suffix and suffix in paths:
                chosen.add(suffix)
                break
            matches = [p for p in paths if p == suffix or p.endswith("/"+suffix)]
            if matches:
                if len(matches) == 1:
                    chosen.add(matches[0])
                break
    return sorted(paths, key=lambda p: p not in chosen)[:LIMIT]


def remaining(path, field):
    import pyarrow.parquet as pq

    if digest(path) != DEV:
        raise ValueError("Unexpected development data")
    rows = pq.read_table(path, columns=["instance_id", "base_commit", field]).to_pylist()
    subset = [r for r in rows if r["instance_id"] not in IDS]
    if len(subset) != 15 or len({r["instance_id"] for r in subset}) != 15:
        raise ValueError("Expected all 15 remaining tasks")
    return subset


def retrieve(data, folder):
    results = []
    for row in remaining(data, "problem_statement"):
        sha = row["base_commit"]
        archive = folder/f"{sha}.tgz"
        files = sources(archive, sha)
        text = row["problem_statement"]
        paths, _ = ranked_paths(text, files)
        if len(paths) < LIMIT:
            raise ValueError("Incomplete index")
        results.append(dict(id=row["instance_id"], sha=sha, archive=digest(archive),
                            hint=bool(FILE.search(text)), bm25=paths[:LIMIT], literal=promote(text, paths)))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("data", "archives", "output"):
        parser.add_argument("--"+key, type=Path, required=True)
    args = parser.parse_args()
    write(args.output, retrieve(args.data, args.archives))


if __name__ == "__main__":
    main()
