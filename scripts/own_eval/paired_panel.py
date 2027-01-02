"""040. Static, no-import selection of two public probes per repository function."""
import ast
import doctest
import json
from pathlib import Path
import sys

from scripts.own_eval import offline_panel as old, offline_upstream, repo_check, repo_panel
from scripts.own_eval.mbpp_run import checked, digest, freeze
from scripts.own_eval.sandbox import HERE, source

PINS = "bcdb2094b1d7f2cd24cd82f5ba6a5820e7ab2dd2efd46e3cfb432b3772be72e6"


def prior_aliases(runs):
    def read(path, sha):
        return json.loads(checked(path, sha).read_bytes())

    blocked = old.previous.blocked_repos(runs)
    blocked.update(old.alias(r) for r in (*old.DEV, *old.PRIOR, *old.ALLOW, *old.OLD))
    reserved = read(runs / "qwen35-023/panel.json", old.PANEL)
    prior = reserved["candidates"] + reserved["development"]
    for batch, sha in old.previous.PREVIOUS.items():
        prior.extend(read(runs / f"qwen35-{batch}/review.json", sha)["records"])
    for batch, sha in (("031", old.SELECTED), ("033", old.previous.TASKS),
                       ("034", old.format_run.TASKS), ("035", offline_upstream.TASKS)):
        prior.extend(read(runs / f"qwen35-{batch}/tasks.json", sha))
    blocked.update(old.alias(row["repo"].rsplit(".", 1)[0]) for row in prior)
    blocked.update(old.alias(p["repo"]) for p in read(HERE / "repo_sources.json", repo_panel.PINS))
    return blocked


def pins_for(runs):
    blocked = prior_aliases(runs)
    pins = json.loads(checked(HERE / "paired_sources.json", PINS).read_bytes())
    for pin in pins:
        key = old.alias(pin["repo"])
        if key in blocked:
            raise ValueError("Repository overlap")
        blocked.add(key)
    return pins


def probes(doc, name):
    seen = []
    for ex in doctest.DocTestParser().get_examples(doc):
        if ex.options or ex.exc_msg:
            continue
        # Reuse the literal-only parser, including optional list/tuple wrappers.
        pair = repo_panel.example(">>> " + ex.source.rstrip("\n").replace("\n", "\n... ") + "\n" + ex.want, name)
        if not pair:
            continue
        expr = ast.parse(pair[0], mode="eval").body
        if expr.func.id != name:
            expr = expr.args[0]
        args = tuple(ast.literal_eval(a) for a in expr.args)
        if args not in seen:
            seen.append(args)
            yield f"assert {pair[0]} == {pair[1]}"
            if len(seen) == 2:
                return


def test_path(path):
    p = Path(path)
    return (p.suffix == ".py" and (p.name.startswith("test") or p.name.endswith("_test.py")
            or any(part in ("test", "tests") for part in p.parts[:-1])))


def select(index, pin, files):
    candidates = []
    for path, data in sorted(files.items()):
        if not path.startswith(pin["prefix"]) or not path.endswith(".py") or test_path(path):
            continue
        for fn in ast.parse(data).body:
            item = repo_panel.spec(index, pin["repo"], path, fn)
            if not item or item["defaults"]:
                continue
            pair = list(probes(ast.get_docstring(fn), fn.name))
            if len(pair) == 2:
                item.update(example=pair[0], second=pair[1],
                            rank=digest(f"mew-repo-040:{pin['repo']}/{path}/{fn.name}"))
                candidates.append(item)
    return sorted(candidates, key=lambda x: x["rank"])


def disjoint(files, item):
    tests = {"tests/" + path: data for path, data in files.items() if test_path(path)}
    return not any(repo_check.overlap(tests, dict(item, example=item[k])) for k in ("example", "second"))


def screen(root):
    pins = pins_for(root.parent)
    repos, tasks, counts = {}, [], []
    for i, pin in enumerate(pins):
        try:
            files = source(root / "upstream" / f"{i}.tgz", pin["sha"], pin["rev"])
        except ValueError as exc:
            if str(exc) != "Invalid archive":
                raise
            counts.append(dict(status="invalid_archive"))
            continue
        if not any(v and k.lower().split(".")[0] in ("license", "licence", "copying")
                   for k, v in files.items()):
            counts.append(dict(status="missing_license"))
            continue
        repos[i] = files
        pool = select(i, pin, files)
        tasks.extend(pool[:4])
        counts.append(dict(status="parsed", candidates=len(pool), selected=min(len(pool), 4)))
    panel = freeze(root / "tasks.json", dict(pins=PINS, counts=counts, tasks=tasks))
    kept = [i for i, t in enumerate(tasks) if disjoint(repos[t["repo"]], t)]
    libraries = sorted({tasks[i]["repo"] for i in kept})
    result = dict(panel=panel, disjoint=kept, libraries=libraries, stop=len(libraries) < 2)
    print(counts, result)
    return freeze(root / "screen.json", result)


if __name__ == "__main__":
    print(screen(Path(sys.argv[1]).resolve()))
