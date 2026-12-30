"""Read-only localization preflight on pinned training repositories, no optimizer."""

import argparse
import io
import re
import tokenize
from collections import Counter
from pathlib import Path

from scripts.swe_path_retrieval import LIMIT, promote
from scripts.swe_read_probe import digest, predict_panels, ranked_paths, sources, write

TRAIN = "f3a7cd934e8cc523b6053298d0abb2c82fd7db2b83f9f2ccba5944545aaa4eb1"
REPOS = ("dask/dask", "pydantic/pydantic", "python/mypy")


def subset(data, field):
    import pyarrow.parquet as pq

    if digest(data) != TRAIN:
        raise ValueError("Expected pinned SWE-Gym-Lite train split")
    rows = pq.read_table(data, columns=["repo", "instance_id", "base_commit", field]).to_pylist()
    selected = []
    for repo in REPOS:
        group = sorted((r for r in rows if r["repo"] == repo), key=lambda r: r["instance_id"])
        selected.extend(group[:4])
    for key in ("instance_id", "base_commit"):
        if len({r[key] for r in selected}) != 4*len(REPOS):
            raise ValueError("Expected distinct training issues and revisions")
    return selected


def declarations(source):
    """Tokenize text only. Ignore comments, string contents and imported names."""
    names = set()
    previous = ""
    try:
        for t in tokenize.generate_tokens(io.StringIO(source).readline):
            if t.type == tokenize.NAME and previous in ("def", "class"):
                names.add(t.string)
            previous = t.string
    except (tokenize.TokenError, SyntaxError):
        return set()
    return names


def evidence(visible, paths, files):
    words = re.findall(r"\b[A-Za-z_]\w*\b", visible)
    first = {word: i for i, word in reversed(list(enumerate(words)))}
    matches = {p: declarations(files[p]) & first.keys() for p in paths}
    frequency = Counter(name for group in matches.values() for name in group)

    def priority(name):
        return frequency[name], first[name], name

    return [dict(path=p, line=min(matches[p], key=priority, default="")) for p in paths]


def prepare(data, archives, tok):
    tasks = []
    for r in subset(data, "problem_statement"):
        sha = r["base_commit"]
        archive = archives/f"{sha}.tgz"
        files = sources(archive, sha)
        issue = r["problem_statement"]
        paths, _ = ranked_paths(issue, files)
        chosen = promote(issue, paths)
        if len(chosen) != LIMIT:
            raise ValueError("Incomplete panel")
        visible = tok.decode(tok.encode(issue, add_special_tokens=False)[:640])
        tasks.append(dict(id=r["instance_id"], repo=r["repo"], sha=sha, archive=digest(archive),
                          issue=issue, candidates=evidence(visible, chosen, files)))
    if len({t["issue"].strip() for t in tasks}) != len(tasks):
        raise ValueError("Duplicate issue text")
    return tasks


def main():
    from transformers import AutoTokenizer

    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("data", "archives", "model", "adapter", "tasks", "output"):
        parser.add_argument("--"+key, type=Path, required=True)
    args = parser.parse_args()
    tok = AutoTokenizer.from_pretrained(args.model, local_files_only=True, padding_side="left")
    tasks = prepare(args.data, args.archives, tok)
    write(args.tasks, tasks)
    predict_panels(args, {"paths": tasks, "lines": tasks}, digest(args.tasks))


if __name__ == "__main__":
    main()
