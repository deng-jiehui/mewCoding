"""Replicate 037's full rewrites; isolate the failed call from the expected output."""
import ast
from collections import Counter
import json
import os
from pathlib import Path
import sys

from scripts.gpu_queue import TEMPFAIL, ready_for_load
from scripts.own_eval import retry_audit, retry_run as prev, rewrite_panel as screen
from scripts.own_eval.mbpp_run import cached, checked, cpu, digest, draft, fmt, freeze

ARMS = ("blind", "rewrite_status", "rewrite_feedback", "rewrite_input")
CONTROLS = ("rewrite_status", "blind", "rewrite_input")


def failed_call(visible):
    source = visible.strip()
    node, = ast.parse(source).body
    if not (isinstance(node, ast.Assert) and isinstance(node.test, ast.Compare)
            and isinstance(node.test.left, ast.Call) and len(node.test.ops) == 1
            and isinstance(node.test.ops[0], ast.Eq)):
        raise ValueError("Unexpected assertion")
    call = ast.get_source_segment(source, node.test.left)
    if not call:
        raise ValueError("Missing call")
    return call


def prompts(tok, description, signature, code, visible):
    old = prev.prompts(tok, description, signature, code, visible)
    result = {a: old[a] for a in ARMS[:-1]}
    numbered = "".join(f"{i}|{s}" for i, s in enumerate(code.splitlines(keepends=True), 1))
    request = (description + "\n" + signature + "\n上次实现未通过检查。\n未通过的调用：" + failed_call(visible)
               + "\n请重写完整函数，不输出行号。上次实现如下。\n" + numbered)
    result["rewrite_input"] = cpu.prompt(tok, request, signature)
    return result


def task(folder, item, description, tests, deps, model, tok, seed=42):
    folder.mkdir(parents=True, exist_ok=True)
    sig = item["signature"]
    text, meta = cpu.prompt(tok, description, sig)
    if meta != item["prompt"]:
        raise ValueError("Draft prompt mismatch")
    first = fmt.sample(folder / "first.json", model, tok, text, meta, seed)
    key = digest(json.dumps([item, tests, first], sort_keys=True))
    base = cached(folder / "first-score.json", key, lambda: prev.initial(first, sig, tests, deps))
    result = dict(id=item["id"], initial=base, status=base["status"],
                  first_cost={k: first[k] for k in ("inputs", "outputs", "seconds")})
    if base["status"] != "visible_fail":
        return result
    code = draft(first["text"])
    variants = prompts(tok, description, sig, code, tests[0])
    if variants["blind"] != (text, meta):
        raise ValueError("Blind prompt mismatch")
    if any(p["tokens"] > fmt.ROOM for _, p in variants.values()):
        return dict(result, status="overflow")
    actions = {a: prev.retry(folder / f"{a}.json", model, tok, *variants[a], seed + 1) for a in ARMS}
    records = {}
    for arm, action in actions.items():
        score_key = digest(json.dumps([key, arm, action], sort_keys=True))
        records[arm] = cached(folder / f"{arm}-score.json", score_key,
                              lambda: prev.grade(code, arm, action, sig, tests, deps, base["outcomes"]))
    return dict(result, status="compared", records=records)


def contrast(matched, control):
    pairs = [(r["records"][control]["outcomes"], r["records"]["rewrite_feedback"]["outcomes"])
             for r in matched]
    valid = [(a, b) for a, b in pairs if a is not None and b is not None]
    gain = sum(not all(a) and all(b) for a, b in valid)
    loss = sum(all(a) and not all(b) for a, b in valid)
    return dict(n=len(valid), unknown=len(pairs)-len(valid), gain=gain, loss=loss,
                exact_p=retry_audit.paired_p(gain, loss))


def summary(items, results):
    matched = [r for r in results if r["status"] == "compared"]
    arms = {}
    for arm in ARMS:
        detail = retry_audit.breakdown(matched, arm)
        records = [r["records"][arm] for r in matched]
        arms[arm] = dict(statuses=dict(Counter(x["status"] for x in records)),
                         **{k: sum(x[k] for x in records) for k in ("inputs", "outputs", "seconds")},
                         **{k: len(v) if isinstance(v, list) else v for k, v in detail.items()})
    return dict(frozen=len(items), eligible=len(results), compared=len(matched), optimizer_steps=0,
                drafts=dict(Counter(r["status"] for r in results)),
                solved=sum(r["initial"].get("outcomes") == [True]*3 for r in results),
                first_cost={k: sum(r["first_cost"][k] for r in results) for k in ("inputs", "outputs", "seconds")},
                calls=len(results)+len(ARMS)*len(matched), arms=arms,
                feedback_vs={k: contrast(matched, k) for k in CONTROLS})


def runner():
    return digest(fmt.pilot.digest(__file__) + fmt.pilot.digest(retry_audit.__file__))


def main(root, expected, program):
    plan = json.loads(checked(root / "verify.json", expected).read_bytes())
    if program != runner() or plan["identity"] != screen.runtime():
        raise ValueError("Changed runtime")
    guard, deps, tok = cpu.setup(root)
    rows, raw = screen.prepare(root, tok)
    items = plan["items"]
    if guard != plan["guard"] or len(items) != 96 or not any(i["status"] == "verified" for i in items):
        raise ValueError("Changed controls or empty cohort")
    for item, baseline in zip(items, raw, strict=True):
        if baseline["status"] == "check_reference":
            ok = item["controls"] == [[True]*3]*2
            baseline.update(controls=item["controls"], status="verified" if ok else "reference_unverified")
        if item != baseline:
            raise ValueError("Changed eligibility")
    folder = Path(os.environ["MEW_JOB_DIR"]) / "rewrite"
    folder.mkdir(parents=True, exist_ok=True)
    freeze(folder / "context.json", dict(plan=expected, runner=program))
    if not ready_for_load("inference"):
        raise SystemExit(TEMPFAIL)
    model = fmt.pilot.load_model(root.parent.parent / "Qwen3.5-4B")
    results = []
    for row, item in zip(rows, items, strict=True):
        if item["status"] == "verified":
            sub = folder / str(item["id"])
            result = task(sub, item, row["text"], row["test_list"], deps, model, tok)
            results.append(fmt.pilot.save(sub / "done.json", result))
            print(len(results), item["id"], result["status"], flush=True)
    print(fmt.pilot.save(folder / "done.json", summary(items, results)), flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), *sys.argv[2:])
