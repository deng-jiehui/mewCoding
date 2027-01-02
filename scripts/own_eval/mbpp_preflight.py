"""CPU admission for the fixed MBPP train screen. Fail closed on runner drift."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import warnings

from scripts.freeze_smith_panel import digest, freeze
from scripts.own_eval import format_run as fmt, mbpp_panel as panel, offline_upstream as upstream
from scripts.own_eval.sandbox import HERE, checked, packages
from scripts.own_eval.verify import controls


def runtime():
    return dict(format=fmt.runtime(), upstream=upstream.runtime(), data=panel.TRAIN, ids=panel.IDS,
                panel=fmt.pilot.digest(panel.__file__), preflight=fmt.pilot.digest(__file__))


def setup(root):
    from transformers import AutoTokenizer

    runs = root.parent
    deps = packages(runs)
    pins = json.loads(checked(HERE / "offline_sources.json", upstream.SOURCES).read_bytes())
    for name, sha in pins["codecs"].items():
        checked(Path("/usr/lib/python3.12/lib-dynload") / name, sha)
    guard = controls(runs, deps, upstream.control_row(runs))
    panel.known_controls(deps)
    model_dir = runs.parent / "Qwen3.5-4B"
    for line in (HERE / "model.sha256").read_text().splitlines():
        sha, name = line.split()
        checked(model_dir / name, sha)
    tok = AutoTokenizer.from_pretrained(model_dir, local_files_only=True, padding_side="left")
    if (tok.eos_token_id, fmt.ROOM, fmt.LIMIT) != (248046, 1728, 320):
        raise ValueError("Changed budget")
    return guard, deps, tok


def prompt(tok, description, signature):
    system = ("根据题意和给定签名实现一个 Python 函数。仅输出包含函数头的完整源码，最多 24 行，"
              "不使用导入、装饰器、嵌套函数、外部依赖、文件或网络。不要输出解释。")
    text = tok.apply_chat_template([dict(role="system", content=system),
                                    dict(role="user", content=description + "\n" + signature)],
                                   tokenize=False, add_generation_prompt=True, enable_thinking=False)
    ids = tok(text)["input_ids"]
    if ids != tok([text], padding=True, return_tensors="pt").input_ids[0].tolist():
        raise ValueError("Tokenizer mismatch")
    return text, dict(tokens=len(ids), sha=digest(text), ids=digest(json.dumps(ids)))


def prepare(rows, seen, tok):
    items = []
    for row in rows:
        item = dict(id=row["task_id"])
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                signature = panel.screen(row, seen)
        except (SyntaxError, TypeError, ValueError, RecursionError) as exc:
            reason = str(exc)
            item["status"] = reason if reason.isidentifier() else "invalid_source_or_test"
        else:
            _, meta = prompt(tok, row["text"], signature)
            item.update(signature=signature, prompt=meta,
                        status="check_reference" if meta["tokens"] <= fmt.ROOM else "overflow")
        items.append(item)
    return items


def verify(root):
    start = runtime()
    guard, deps, tok = setup(root)
    rows = panel.rows(root)
    items = prepare(rows, panel.previous_issues(root.parent), tok)

    def check(pair):
        row, item = pair
        if item["status"] == "check_reference":
            results = [panel.score(row["code"], item["signature"], row["test_list"], deps) for _ in range(2)]
            item["controls"] = results
            item["status"] = "verified" if results == [[True] * 3] * 2 else "reference_unverified"

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(check, zip(rows, items, strict=True)))
    if start != runtime():
        raise ValueError("Runtime changed")
    return dict(identity=start, guard=guard, items=items)


if __name__ == "__main__":
    plan = verify(Path(sys.argv[1]).resolve())
    print(Counter(x["status"] for x in plan["items"]))
    print(freeze(Path(sys.argv[2]), plan))
