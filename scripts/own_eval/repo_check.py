"""039. Gate a masked function on a separate public example and real upstream tests."""
import ast
from collections import Counter
import json
from pathlib import Path
import sys
import textwrap

from scripts.own_eval import offline_upstream, repo_panel, rewrite_run
from scripts.own_eval.mbpp_run import checked, cpu, digest, fmt, freeze, panel
from scripts.own_eval.sandbox import run

TASKS = "733b2be990c754ed6b9ecb6db6516851344edd3b95f762e392f256842e14fc36"
SIGNAL = "test_mew_signal.py"


def runtime():
    return dict(old=rewrite_run.screen.runtime(), runner=rewrite_run.runner(),
                program=fmt.pilot.digest(rewrite_run.__file__), spec=fmt.pilot.digest(repo_panel.__file__),
                check=fmt.pilot.digest(__file__), pins=repo_panel.PINS, tasks=TASKS)


def inputs(root):
    repos = repo_panel.sources(root)
    tasks = json.loads(checked(root / "tasks.json", TASKS).read_bytes())
    if tasks != repo_panel.select(repos) or len(tasks) != 16:
        raise ValueError("Changed task panel")
    return repos, tasks


def overlap(files, item):
    expr = ast.parse(item["example"]).body[0].test.left
    if expr.func.id in ("list", "tuple") and isinstance(expr.args[0], ast.Call):
        expr = expr.args[0]
    args = [ast.literal_eval(arg) for arg in expr.args]
    expected = ast.literal_eval(ast.parse(item["example"]).body[0].test.comparators[0])
    if str(expected) in item["description"]:
        return True
    # Conservative: also reject an input literal occurring in a different upstream test.
    for path, data in files.items():
        if not path.endswith(".py") or not path.startswith(("tests/", "test_")):
            continue
        present = set()
        for node in ast.walk(ast.parse(data)):
            if isinstance(node, (ast.Constant, ast.Tuple, ast.List, ast.Dict, ast.Set, ast.UnaryOp)):
                try:
                    present.add(str(ast.literal_eval(node)))
                except (ValueError, TypeError):
                    pass
        if all(str(arg) in present for arg in args):
            return True
    return False


def replace(files, item, code):
    # Trusted sentinel, or a single restricted body. Retain the declaration, defaults and docstring.
    if code is None:
        body = [ast.Raise(exc=ast.Call(func=ast.Name(id="AssertionError", ctx=ast.Load()),
                                      args=[], keywords=[]), cause=None)]
    else:
        fn, signature = panel.function(code)
        if signature != item["signature"] or len(code.splitlines()) > 24:
            raise ValueError("Wrong signature or length")
        body = fn.body
    path = item["path"]
    src = files[path].decode()
    tree = ast.parse(src)
    target, = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == item["name"]]
    if not ast.get_docstring(target) or len(target.body) < 2 or target.body[0].end_lineno >= target.body[1].lineno:
        raise ValueError("Unsupported declaration")
    lines = src.splitlines(keepends=True)
    start = target.body[1].lineno-1
    rendered = textwrap.indent("\n".join(ast.unparse(n) for n in body), " " * target.body[1].col_offset)
    changed = "".join(lines[:start]) + rendered + "\n" + "".join(lines[target.end_lineno:])
    target.body[1:] = body
    if ast.dump(ast.parse(changed)) != ast.dump(tree):
        raise ValueError("Out-of-scope edit")
    return {**files, path: changed.encode()}


def outcomes(files, deps, target="."):
    report = run(files, deps, target)
    results = report["outcomes"]
    if (report["invalid"] or not results or set(results.values()) - {"passed", "failed"}
            or report["exit"] != int("failed" in results.values())):
        raise ValueError("Incomplete suite")
    return {k: v == "passed" for k, v in results.items()}


def visible(files, item, deps):
    if SIGNAL in files:
        raise ValueError("Conflicting fixture")
    fixture = (f"from {item['module']} import {item['name']}\n"
               f"def test_signal():\n    {item['example']}\n")
    result = outcomes({**files, SIGNAL: fixture.encode()}, deps, SIGNAL)
    if set(result) != {SIGNAL+"::test_signal"}:
        raise ValueError("Unexpected signal")
    return result[SIGNAL+"::test_signal"]


def qualify(files, item, deps, inventory, tok):
    if overlap(files, item):
        return dict(status="example_overlap")
    if item["defaults"]:
        return dict(status="unsupported_defaults")
    try:
        if not visible(files, item, deps):
            return dict(status="bad_example")
        broken = replace(files, item, None)
        if visible(broken, item, deps):
            return dict(status="insensitive_example")
        bad = outcomes(broken, deps)
        if sorted(bad) != inventory or all(bad.values()):
            return dict(status="insensitive_or_changed_suite")
        _, meta = cpu.prompt(tok, item["description"], item["signature"])
        return dict(status="verified" if meta["tokens"] <= fmt.ROOM else "overflow",
                    prompt=meta, detected=sum(not x for x in bad.values()))
    except (SyntaxError, ValueError, TimeoutError) as exc:
        return dict(status="unverified", reason=type(exc).__name__)


def verify(root):
    start = runtime()
    repos, tasks = inputs(root)
    guard, deps, tok = cpu.setup(root)
    pairs = [offline_upstream.pair(files, deps) for _, files in repos]
    inventory = [sorted(p["checks"][0]["outcomes"]) if p["ok"] else [] for p in pairs]
    items = []
    for i, item in enumerate(tasks):
        k = item["repo"]
        result = qualify(repos[k][1], item, deps, inventory[k], tok) if inventory[k] else dict(status="upstream")
        items.append(dict(index=i, **result))
        print(i, result["status"], result.get("detected"), flush=True)
    if runtime() != start:
        raise ValueError("Runtime drift")
    return dict(identity=start, guard=guard, items=items, pairs=pairs, inventory=inventory)


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    plan = verify(root)
    print(Counter(i["status"] for i in plan["items"]))
    print(freeze(root / "verify.json", plan))
