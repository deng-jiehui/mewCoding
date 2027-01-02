"""Independent MBPP train retry screen, disjoint from the format diagnostic."""
import ast
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import warnings

from scripts.own_eval import mbpp_run as prior
from scripts.own_eval.mbpp_run import cpu, panel, fmt, checked, digest, freeze

IDS = "b81502e364eb3b996af0ca49c638818bb883d51924f6632d745bd81152f50e9c"


def ids():
    return sorted(range(601, 975), key=lambda n: digest(f"mew-mbpp-v1:{n}"))[64:160]


def runtime():
    return dict(cpu=cpu.runtime(), prior=fmt.pilot.digest(prior.__file__),
                selection=IDS, panel=fmt.pilot.digest(__file__))


def input_key(test):
    # The screen already requires a direct call on literal arguments.
    call = ast.parse(test.strip()).body[0].test.left
    return ast.dump(call)


def previous_keys(rows):
    result = set()
    for row in rows:
        result.add(panel.issue_hash(row["text"]))
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                nodes = ast.parse(row["code"]).body
            for f in nodes:
                if isinstance(f, ast.FunctionDef):
                    result.add(digest(f"def {f.name}({', '.join(a.arg for a in f.args.args)}):"))
            assertions = [ast.dump(ast.parse(s.strip()).body[0].test) for s in row["test_list"]]
            result.add(digest(json.dumps(sorted(assertions))))
        except (SyntaxError, AttributeError, IndexError) as exc:
            raise ValueError("Cannot check prior identities") from exc
    return result


def prepare(root, tok):
    import pyarrow.parquet as pq

    old = root.parent / "qwen35-036"
    selected = json.loads(checked(root / "ids.json", IDS).read_bytes())
    if selected != ids() or set(selected) & set(panel.task_ids()):
        raise ValueError("Changed or overlapping split")
    seen = previous_keys(panel.rows(old)) | panel.previous_issues(root.parent)
    data = pq.read_table(checked(old / "train.parquet", panel.TRAIN),
                         filters=[("task_id", "in", selected)]).to_pylist()
    mapping = {r["task_id"]: r for r in data}
    if len(mapping) != len(data) or len(mapping) != 96:
        raise ValueError("Invalid train cohort")
    rows = [mapping[i] for i in selected]
    items = cpu.prepare(rows, seen, tok)
    for row, item in zip(rows, items, strict=True):
        if item["status"] == "check_reference" and len(set(map(input_key, row["test_list"]))) != 3:
            item["status"] = "duplicate_input"
    return rows, items


def verify(root):
    start = runtime()
    guard, deps, tok = cpu.setup(root)
    rows, items = prepare(root, tok)

    def check(pair):
        row, item = pair
        if item["status"] == "check_reference":
            controls = [panel.score(row["code"], item["signature"], row["test_list"], deps) for _ in range(2)]
            item.update(controls=controls, status="verified" if controls == [[True] * 3] * 2
                        else "reference_unverified")

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(check, zip(rows, items, strict=True)))
    if runtime() != start:
        raise ValueError("Runtime changed")
    return dict(identity=start, guard=guard, items=items)


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    print(freeze(root / "ids.json", ids()))
    plan = verify(root)
    print(Counter(i["status"] for i in plan["items"]))
    print(freeze(root / "verify.json", plan))
