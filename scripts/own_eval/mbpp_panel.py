"""036. Train-only MBPP fixtures. Keep function bodies and all tests out of prompts."""
import ast
import json
from pathlib import Path
import re
import sys
import textwrap

from scripts.freeze_smith_panel import digest, freeze
from scripts.own_eval import format_panel, format_run, offline_upstream
from scripts.own_eval.sandbox import checked, run
from scripts.own_repair_preflight import PANEL, SELECTED, issue_hash

REV = "4bb6404fdc6cacfda99d4ac4205087b89d32030c"
TRAIN = "09d125ca31edacb7800be8c67c45abff618faf0214ff551291817d06bdb914ae"
IDS = "12e990c6f7910d8d85c480a147ab501fb5a0f9c6666d0a81a9145e4102915fbf"
BUILTINS = set(("abs all any bin bool chr dict divmod enumerate filter float frozenset hex int isinstance "
                "len list map max min oct ord pow range reversed round set sorted str sum tuple zip").split())
METHODS = set(("add append capitalize casefold center clear copy count discard endswith extend find get "
               "index insert intersection isalpha isalnum isdigit islower isnumeric isspace isupper "
               "items join keys lower lstrip partition pop remove replace reverse rfind rindex rsplit "
               "rstrip setdefault sort split splitlines startswith strip swapcase title union update "
               "upper values zfill bit_length bit_count").split())
ALLOWED = (ast.FunctionDef, ast.arguments, ast.arg, ast.Return, ast.Assign, ast.AugAssign,
           ast.Expr, ast.Pass, ast.If, ast.IfExp, ast.For, ast.While, ast.Break, ast.Continue,
           ast.Constant, ast.Name, ast.Tuple, ast.List, ast.Dict, ast.Set, ast.Call, ast.keyword,
           ast.BinOp, ast.BoolOp, ast.Compare, ast.UnaryOp, ast.operator, ast.unaryop, ast.boolop,
           ast.cmpop, ast.expr_context, ast.Subscript, ast.Slice, ast.Attribute, ast.ListComp,
           ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.comprehension, ast.Starred)


def task_ids():
    return sorted(range(601, 975), key=lambda n: digest(f"mew-mbpp-v1:{n}"))[:64]


def previous_issues(runs):
    panel = json.loads(checked(runs / "qwen35-023/panel.json", PANEL).read_bytes())
    historical = panel["candidates"] + panel["development"]
    for batch, sha in format_panel.PREVIOUS.items():
        old = checked(runs / f"qwen35-{batch}/review.json", sha)
        historical.extend(json.loads(old.read_bytes())["records"])
    for batch, sha in (("031", SELECTED), ("033", format_panel.TASKS), ("034", format_run.TASKS),
                       ("035", offline_upstream.TASKS)):
        old = checked(runs / f"qwen35-{batch}/tasks.json", sha)
        historical.extend(json.loads(old.read_bytes()))
    return {t["issue_sha256"] for t in historical}


def rows(root):
    import pyarrow.parquet as pq

    ids = json.loads(checked(root / "ids.json", IDS).read_bytes())
    if ids != task_ids():
        raise ValueError("Changed selection")
    path = checked(root / "train.parquet", TRAIN)
    if sorted(pq.read_table(path, columns=["task_id"])["task_id"].to_pylist()) != list(range(601, 975)):
        raise ValueError("Not the full training split")
    selected = pq.read_table(path, filters=[("task_id", "in", ids)]).to_pylist()
    index = {r["task_id"]: r for r in selected}
    return [index[i] for i in ids]


def function(code):
    """Reduce the permitted grammar. The OS worker remains mandatory for every execution."""
    if len(code.encode()) > 8192 or re.search(r"(?m)^\s*#.*coding[:=]", code):
        raise ValueError("source")
    tree = ast.parse(code)
    if ast.dump(tree) != ast.dump(ast.parse(code.encode())):
        raise ValueError("source_encoding")
    body = tree.body
    if len(body) != 1 or not isinstance(body[0], ast.FunctionDef):
        raise ValueError("structure")
    f = body[0]
    a = f.args
    if (f.decorator_list or f.returns or getattr(f, "type_params", []) or a.posonlyargs or a.vararg
            or a.kwonlyargs or a.kwarg or a.defaults or any(x.annotation for x in a.args)):
        raise ValueError("signature")
    keys = [p.arg for p in a.args]
    if len(set(keys)) != len(keys) or f.name.startswith("_") or f.name in BUILTINS:
        raise ValueError("signature")
    nodes = list(ast.walk(f))
    local = set(keys) | {n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    for node in nodes:
        if not isinstance(node, ALLOWED) or (isinstance(node, ast.FunctionDef) and node is not f):
            raise ValueError("syntax_scope")
        if isinstance(node, ast.Name) and (node.id.startswith("__") or node.id in format_run.pilot.BLOCK
                                          or node.id not in local | BUILTINS | {f.name}):
            raise ValueError("name_scope")
        if isinstance(node, ast.Attribute) and (node.attr not in METHODS or not isinstance(node.ctx, ast.Load)):
            raise ValueError("attribute_scope")
        if isinstance(node, ast.Call) and not (
                isinstance(node.func, ast.Attribute) or
                (isinstance(node.func, ast.Name) and node.func.id in BUILTINS | {f.name})):
            raise ValueError("call_scope")
    # Detect invalid control flow, duplicate arguments, etc. without executing the code.
    compile(tree, "solution.py", "exec")
    return f, f"def {f.name}({', '.join(keys)}):"


def checks(name, tests):
    if len(tests) != 3:
        raise ValueError("test_count")
    parsed = []
    for test in tests:
        body = ast.parse(test.strip()).body
        if len(body) != 1 or not isinstance(body[0], ast.Assert) or body[0].msg:
            raise ValueError("assertion")
        expr = body[0].test
        if not (isinstance(expr, ast.Compare) and len(expr.ops) == 1 and isinstance(expr.ops[0], ast.Eq)
                and isinstance(expr.left, ast.Call) and isinstance(expr.left.func, ast.Name)
                and expr.left.func.id == name and not expr.left.keywords):
            raise ValueError("assertion")
        for literal in [*expr.left.args, expr.comparators[0]]:
            ast.literal_eval(literal)
        parsed.append(ast.dump(expr))
    if len(set(parsed)) != 3:
        raise ValueError("duplicate_assertion")
    return digest(json.dumps(sorted(parsed)))


def score(code, signature, tests, deps):
    f, actual = function(code)
    if actual != signature:
        raise ValueError("signature")
    checks(f.name, tests)
    suite = f"from solution import {f.name}\n"
    for i, test in enumerate(tests):
        suite += f"\ndef test_{i}():\n    try:\n" + textwrap.indent(test.strip(), "        ")
        suite += "\n    except (MemoryError, RecursionError):\n        import pytest\n        pytest.skip()\n"
    files = {"solution.py": code.encode(), "test_cases.py": suite.encode()}
    try:
        result = run(files, deps, "test_cases.py", timeout=8)
    except (ValueError, TimeoutError):
        return None
    keys = [f"test_cases.py::test_{i}" for i in range(3)]
    outcomes = result["outcomes"]
    if (result["invalid"] or set(outcomes) != set(keys) or set(outcomes.values()) - {"passed", "failed"}
            or result["exit"] != int("failed" in outcomes.values())):
        return None
    return [outcomes[k] == "passed" for k in keys]


def known_controls(deps):
    tests = ["assert add(1, 2) == 3", "assert add(0, 0) == 0", "assert add(-2, 4) == 2"]
    sig = "def add(a, b):"
    for op, expected in [("-", [False, True, False]), ("+", [True] * 3)]:
        if score(f"{sig}\n    return a {op} b\n", sig, tests, deps) != expected:
            raise RuntimeError("Assertion control failed")


def screen(row, seen):
    if row["test_setup_code"].strip() or row["challenge_test_list"]:
        raise ValueError("extra_setup_or_challenge")
    f, signature = function(row["code"])
    test_hash = checks(f.name, row["test_list"])
    keys = {issue_hash(row["text"]), digest(signature), test_hash}
    if keys & seen:
        raise ValueError("duplicate")
    seen.update(keys)
    return signature


if __name__ == "__main__":
    print(freeze(Path(sys.argv[1]) / "ids.json", task_ids()))
