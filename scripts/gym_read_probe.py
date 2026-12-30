"""Read-only localization preflight on pinned training repositories, no optimizer."""

import argparse
import ast
import io
import math
import re
import tokenize
from collections import Counter
from pathlib import Path

from scripts.swe_path_retrieval import LIMIT, promote
from scripts.swe_read_probe import digest, predict_panels, ranked_paths, sources, terms, write

TRAIN = "f3a7cd934e8cc523b6053298d0abb2c82fd7db2b83f9f2ccba5944545aaa4eb1"
REPOS = ("dask/dask", "pydantic/pydantic", "python/mypy")
SCOPE_REPOS = ("iterative/dvc", "facebookresearch/hydra", "modin-project/modin")


def subset(data, field, *, scope=False):
    import pyarrow.parquet as pq

    if digest(data) != TRAIN:
        raise ValueError("Expected pinned SWE-Gym-Lite train split")
    rows = pq.read_table(data, columns=["repo", "instance_id", "base_commit", field]).to_pylist()
    selected = []
    repos = SCOPE_REPOS if scope else REPOS
    for repo in repos:
        group = sorted((r for r in rows if r["repo"] == repo), key=lambda r: r["instance_id"])
        selected.extend(group[:4])
    for key in ("instance_id", "base_commit"):
        if len({r[key] for r in selected}) != 4*len(repos):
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


def enclosing(source, lineno):
    """Use syntax alone, without importing the package or evaluating any expressions."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return ""
    scopes = [n for n in ast.walk(tree)
              if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
              and n.lineno <= lineno <= n.end_lineno]
    return ".".join(n.name for n in sorted(scopes, key=lambda n: n.lineno))


def snippets(visible, paths, files, weight, tok):
    query = set(terms(visible))

    def score(line):
        return math.fsum(weight.get(w, 0) for w in sorted(query.intersection(terms(line[:200]))))

    candidates = []
    for path in paths:
        source = files[path]
        lines = source.split("\n")
        best = max(range(len(lines)), key=lambda i: score(lines[i]))
        text = lines[best][:200].strip() if score(lines[best]) else ""
        line = tok.decode(tok.encode(text, add_special_tokens=False)[:32])
        name = enclosing(source, best+1) if line else ""
        annotated = f"{line} | {name}" if name else line
        scoped = tok.decode(tok.encode(annotated, add_special_tokens=False)[:48])
        candidates.append(dict(path=path, line=line, scoped=scoped))
    return candidates


def panels(tasks, scope):
    views = {"paths": tasks, "lines": tasks}
    if scope:
        views["scoped"] = [dict(t, candidates=[dict(c, line=c["scoped"]) for c in t["candidates"]])
                           for t in tasks]
    return views


def prepare(data, archives, tok, *, scope=False):
    tasks = []
    for r in subset(data, "problem_statement", scope=scope):
        sha = r["base_commit"]
        archive = archives/f"{sha}.tgz"
        files = sources(archive, sha)
        issue = r["problem_statement"]
        paths, weight = ranked_paths(issue, files)
        chosen = promote(issue, paths)
        if len(chosen) != LIMIT:
            raise ValueError("Incomplete panel")
        visible = tok.decode(tok.encode(issue, add_special_tokens=False)[:640])
        candidates = (snippets(visible, chosen, files, weight, tok) if scope
                      else evidence(visible, chosen, files))
        tasks.append(dict(id=r["instance_id"], repo=r["repo"], sha=sha, archive=digest(archive),
                          issue=issue, candidates=candidates))
    if len({t["issue"].strip() for t in tasks}) != len(tasks):
        raise ValueError("Duplicate issue text")
    return tasks


def main():
    from transformers import AutoTokenizer

    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("data", "archives", "model", "adapter", "tasks", "output"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--scope", action="store_true")
    args = parser.parse_args()
    tok = AutoTokenizer.from_pretrained(args.model, local_files_only=True, padding_side="left")
    tasks = prepare(args.data, args.archives, tok, scope=args.scope)
    write(args.tasks, tasks)
    predict_panels(args, panels(tasks, args.scope), digest(args.tasks))


if __name__ == "__main__":
    main()
