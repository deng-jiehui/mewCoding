"""First-read replay on two locked retrieval panels from 15 Lite development issues."""

import argparse
import json
from pathlib import Path

from scripts.swe_path_retrieval import remaining
from scripts.swe_read_probe import digest, predict_panels

RANKINGS = "e60fc2c1392383e5da648e7f9f16cf1aafd6678562a1d1d6e0fbe2fd14ce873d"


def panels(data, rankings):
    if digest(rankings) != RANKINGS:
        raise ValueError("Expected the frozen 15 pairs")
    pairs = json.loads(rankings.read_text("utf-8"))
    views = {"bm25": [], "literal": []}
    for pair, item in zip(pairs, remaining(data, "problem_statement"), strict=True):
        if (pair["id"], pair["sha"]) != (item["instance_id"], item["base_commit"]):
            raise ValueError("Mismatched public input")
        for arm, tasks in views.items():
            tasks.append(dict(id=pair["id"], issue=item["problem_statement"], sha=pair["sha"],
                              archive=pair["archive"], candidates=[dict(path=p) for p in pair[arm]]))
    return views


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("data", "rankings", "model", "adapter", "output"):
        parser.add_argument("--"+key, type=Path, required=True)
    args = parser.parse_args()
    predict_panels(args, panels(args.data, args.rankings), RANKINGS)


if __name__ == "__main__":
    main()
