"""Retrospective lexical controls and error attribution for the 15 Lite dev choices."""

import argparse
from pathlib import Path

from scripts.audit_contracts import paired
from scripts.score_swe_choice import score
from scripts.score_swe_read import targets
from scripts.swe_lexical import rank_visible
from scripts.swe_path_choice import panels
from scripts.swe_path_retrieval import remaining
from scripts.swe_read_probe import write


def breakdown(ranking, lexical, refs, misses):
    if ranking.keys() != refs.keys() or lexical.keys() != refs.keys():
        raise ValueError("Inconsistent task IDs")
    if any(sorted(ranking[k]) != sorted(lexical[k]) for k in refs):
        raise ValueError("Lexical pool changed")
    absent = {k for k in refs if not refs[k].intersection(ranking[k])}
    if not absent <= misses <= refs.keys():
        raise ValueError("Inconsistent misses")
    raw = {k: ranking[k][0] in refs[k] for k in refs}
    control = {k: lexical[k][0] in refs[k] for k in refs}
    model = {k: k not in misses for k in refs}
    return dict(raw=sum(raw.values()), lexical=sum(control.values()), excluded=sorted(absent),
                wrong_choice=sorted(misses-absent), lexical_to_model=paired(control, model))


def audit(data, rankings, results, archives, tok):
    views = panels(data, rankings)
    orders = {}
    for arm, tasks in views.items():
        raw, lexical = {}, {}
        for t in tasks:
            issue = tok.decode(tok.encode(t["issue"], add_special_tokens=False)[:640])
            paths = [c["path"] for c in t["candidates"]]
            raw[t["id"]] = paths
            lexical[t["id"]] = rank_visible(issue, paths)
        orders[arm] = raw, lexical
    # Only now open the scoring columns, with all rankings already fixed.
    report = score(data, rankings, results, archives)
    refs = {row["instance_id"]: targets(row["patch"]) for row in remaining(data, "patch")}
    return {name: breakdown(*orders[name.split("-", 1)[1]], refs, set(stats["misses"]))
            for name, stats in report["arms"].items()}


if __name__ == "__main__":
    from transformers import AutoTokenizer

    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("data", "rankings", "results", "archives", "model", "output"):
        parser.add_argument("--"+key, type=Path, required=True)
    args = parser.parse_args()
    tok = AutoTokenizer.from_pretrained(args.model, local_files_only=True, padding_side="left")
    write(args.output, audit(args.data, args.rankings, args.results, args.archives, tok))
