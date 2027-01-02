"""One equal-budget retry per arm. Only the first assertion may trigger or inform retries."""
import ast
from collections import Counter
import json
import os
from pathlib import Path
import sys
import time

from scripts.gpu_queue import TEMPFAIL, ready_for_load
from scripts.own_eval import retry_panel as screen
from scripts.own_eval.mbpp_run import INVALID, cached, checked, cpu, digest, draft, fmt, freeze, panel

ARMS = ("blind", "rewrite_status", "rewrite_feedback", "line_status", "line_feedback")
PAIRS = (("rewrite_status", "rewrite_feedback"), ("line_status", "line_feedback"),
         *(("blind", a) for a in ARMS[1:]))


def prompts(tok, description, signature, code, visible):
    result = {"blind": cpu.prompt(tok, description, signature)}
    numbered = "".join(f"{i}|{s}" for i, s in enumerate(code.splitlines(keepends=True), 1))
    for arm in ARMS[1:]:
        issue = description + "\n" + signature + "\n上次实现未通过检查。"
        if arm.endswith("_feedback"):
            issue += "\n未通过的断言：" + visible
        if arm.startswith("line_"):
            text = fmt.panel.render(tok, issue, {"solution.py": code}, ranges=True, minimal=False)
        else:
            request = issue + "\n请重写完整函数，不输出行号。上次实现如下。\n" + numbered
            text = cpu.prompt(tok, request, signature)[0]
        ids = tok(text)["input_ids"]
        if ids != tok([text], padding=True, return_tensors="pt").input_ids[0].tolist():
            raise ValueError("Mismatched tokenizer")
        result[arm] = text, dict(tokens=len(ids), sha=digest(text), ids=digest(json.dumps(ids)))
    return result


def retry(path, model, tok, text, meta, seed=43):
    import torch
    from transformers import set_seed

    if meta["sha"] != digest(text) or meta["tokens"] > fmt.ROOM:
        raise ValueError("Changed or oversized prompt")
    if path.exists():
        action = json.loads(path.read_bytes())
    else:
        set_seed(seed)
        start = time.monotonic()
        action, = fmt.pilot.generate(model, tok, [text], sampling=True, max_new_tokens=fmt.LIMIT,
                                     record_truncated=True)
        torch.cuda.synchronize()
        action.update(seed=seed, prompt=meta, seconds=time.monotonic()-start,
                      peak_bytes=torch.cuda.max_memory_allocated())
    if (action["seed"] != seed or action["prompt"] != meta or action["inputs"] != meta["tokens"]
            or not 0 < action["outputs"] <= fmt.LIMIT or action["truncated"] != ("partial" in action)
            or (action["truncated"] and (action["outputs"] != fmt.LIMIT or action["text"]))):
        raise ValueError("Invalid retry checkpoint")
    return action if path.exists() else fmt.pilot.save(path, action)


def initial(action, signature, tests, deps):
    if action["truncated"]:
        return dict(status="truncated")
    try:
        code = draft(action["text"])
        outcomes = panel.score(code, signature, tests, deps)
    except INVALID:
        return dict(status="rejected_draft")
    if outcomes is None:
        return dict(status="unverified")
    return dict(status="visible_pass" if outcomes[0] else "visible_fail", outcomes=outcomes)


def candidate(code, arm, action):
    if arm.startswith("line_"):
        files = {"solution.py": code.encode()}
        view = {"solution.py": code}
        status, stage, changed = fmt.apply(files, view, action, True)
        if status == "applied":
            return status, None, changed["solution.py"].decode()
        if status == "rejected_edit":
            # Distinguish a syntactically identical replacement without applying it.
            from scripts.own_eval.mbpp_audit import equivalent
            if equivalent(code, action):
                status = "same_ast"
        return status, stage, None
    if action["truncated"]:
        return "truncated", "code", None
    replacement = draft(action["text"])
    if ast.dump(ast.parse(replacement)) == ast.dump(ast.parse(code)):
        return "same_ast", None, None
    return "applied", None, replacement


def grade(code, arm, action, signature, tests, deps, before):
    outcomes = before
    try:
        status, stage, replacement = candidate(code, arm, action)
        if replacement is not None:
            if len(replacement.splitlines()) > 24:
                raise ValueError("Long replacement")
            outcomes = panel.score(replacement, signature, tests, deps)
    except INVALID:
        status, stage = "rejected", None
    ok = outcomes is not None
    return dict(status=status, stage=stage, outcomes=outcomes,
                repaired=ok and all(outcomes), hidden_pass=ok and all(outcomes[1:]),
                hidden_gain=ok and not all(before[1:]) and all(outcomes[1:]),
                hidden_fixed=sum(not a and b for a, b in zip(before[1:], outcomes[1:], strict=True)) if ok else None,
                regression=any(a and not b for a, b in zip(before[1:], outcomes[1:], strict=True)) if ok else None,
                **{k: action[k] for k in ("inputs", "outputs", "seconds")})


def task(folder, item, description, tests, deps, model, tok):
    folder.mkdir(parents=True, exist_ok=True)
    sig = item["signature"]
    text, meta = cpu.prompt(tok, description, sig)
    if meta != item["prompt"]:
        raise ValueError("Changed draft prompt")
    first = fmt.sample(folder / "first.json", model, tok, text, meta)
    key = digest(json.dumps([item, tests, first], sort_keys=True))
    base = cached(folder / "first-score.json", key, lambda: initial(first, sig, tests, deps))
    result = dict(id=item["id"], initial=base, status=base["status"],
                  first_cost={k: first[k] for k in ("inputs", "outputs", "seconds")})
    if base["status"] != "visible_fail":
        return result
    code = draft(first["text"])
    variants = prompts(tok, description, sig, code, tests[0])
    if variants["blind"] != (text, meta):
        raise ValueError("Blind retry differs from draft prompt")
    if any(m["tokens"] > fmt.ROOM for _, m in variants.values()):
        return dict(result, status="overflow")
    actions = {a: retry(folder / f"{a}.json", model, tok, *variants[a]) for a in ARMS}
    records = {}
    for arm, action in actions.items():
        score_key = digest(json.dumps([key, arm, action], sort_keys=True))
        records[arm] = cached(folder / f"{arm}-score.json", score_key,
                              lambda: grade(code, arm, action, sig, tests, deps, base["outcomes"]))
    return dict(result, status="compared", records=records)


def summary(items, results):
    matched = [r["records"] for r in results if r["status"] == "compared"]
    arms, pairs = {}, {}
    for a in ARMS:
        records = [r[a] for r in matched]
        arms[a] = dict(statuses=dict(Counter(x["status"] for x in records)),
                       stages=dict(Counter(x["stage"] for x in records if x["stage"])),
                       unverified=sum(x["outcomes"] is None for x in records),
                       **{k: sum(x[k] or 0 for x in records) for k in
                          ("inputs", "outputs", "seconds", "repaired", "hidden_pass",
                           "hidden_gain", "hidden_fixed", "regression")})
    for a, b in PAIRS:
        paired = [(r[a], r[b]) for r in matched if all(r[k]["outcomes"] is not None for k in (a, b))]
        pairs[a + "_to_" + b] = dict(n=len(paired),
            gain=sum(not x["repaired"] and y["repaired"] for x, y in paired),
            loss=sum(x["repaired"] and not y["repaired"] for x, y in paired),
            new_regressions=sum(not x["regression"] and y["regression"] for x, y in paired))
    return dict(frozen=len(items), eligible=len(results), compared=len(matched), optimizer_steps=0,
                drafts=dict(Counter(r["status"] for r in results)),
                solved=sum(r["initial"].get("outcomes") == [True]*3 for r in results),
                first_cost={k: sum(r["first_cost"][k] for r in results) for k in ("inputs", "outputs", "seconds")},
                calls=len(results)+len(ARMS)*len(matched), arms=arms, pairs=pairs)


def runner():
    from scripts.own_eval import mbpp_audit
    return digest(fmt.pilot.digest(__file__) + fmt.pilot.digest(mbpp_audit.__file__))


def main(root, expected, program):
    plan = json.loads(checked(root / "verify.json", expected).read_bytes())
    if program != runner() or plan["identity"] != screen.runtime():
        raise ValueError("Changed program or preflight")
    guard, deps, tok = cpu.setup(root)
    rows, raw = screen.prepare(root, tok)
    items = plan["items"]
    if guard != plan["guard"] or len(items) != 96 or not any(i["status"] == "verified" for i in items):
        raise ValueError("Changed controls or empty panel")
    for admitted, original in zip(items, raw, strict=True):
        if original["status"] == "check_reference":
            ok = admitted["controls"] == [[True]*3]*2
            original.update(controls=admitted["controls"], status="verified" if ok else "reference_unverified")
        if admitted != original:
            raise ValueError("Changed eligibility")
    folder = Path(os.environ["MEW_JOB_DIR"]) / "retry"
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
