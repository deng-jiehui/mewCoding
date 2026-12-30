"""Compare unconstrained and contract-aware decoding on trusted local config fixtures."""

import argparse
import ast
import hashlib
import json
import time
from pathlib import Path

from mewcode.training.workspace import FEEDBACK, first_step, prompt, readonly_notice, schema, validate
from scripts.eval_protocol import EndAfterCall, structured
from scripts.eval_workspace import generate


R8_SHA256 = "796e00c3a35010e030db9dbdfed77e5891b1be563e02b3b7e8f4119b48f60fa3"


def load_cases(path, split):
    cases = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    if not cases or len({c["id"] for c in cases}) != len(cases):
        raise ValueError("Expected distinct cases")
    for c in cases:
        validate(c["files"])
        if c["split"] != split or c["mode"] not in ("serial", "batch"):
            raise ValueError("Invalid split or contract")
        if c["group"] not in ("serial", "batch", "deny", "single") or (
            (c["mode"] == "batch") != (c["group"] == "batch")
        ):
            raise ValueError("Invalid group")
        if (not set(c["readonly"]) <= c["files"].keys()
                or c["expected"].keys() != c["files"].keys()
                or any(c["expected"][p] != c["files"][p] for p in c["readonly"])):
            raise ValueError("Invalid permissions")
        if not passed(c, c["expected"]):
            raise ValueError("Bad config fixture")
        if (c["group"] == "deny") != passed(c, c["files"]):
            raise ValueError("Invalid initial state")
    if {c["group"] for c in cases} != {"serial", "batch", "single", "deny"}:
        raise ValueError("Incomplete panel")
    for mode in ("batch", "serial"):
        requests = [c["issue"] for c in cases if c["group"] == mode]
        if len(requests) != len(set(requests)):
            raise ValueError("Duplicate request")
    def pairs(mode):
        return {c["issue"]: (c["files"], c["readonly"], c["expected"])
                for c in cases if c["group"] == mode}
    if pairs("batch") != pairs("serial"):
        raise ValueError("Expected paired requests")
    return cases


def passed(case, state):
    """Only compare literal assignments. Never execute model-generated code."""
    if state.keys() != case["files"].keys():
        return False
    try:
        for path, expected in case["expected"].items():
            if expected == case["files"][path] and state[path] != expected:
                return False
            target = ast.parse(expected)
            if not target.body or any(
                not isinstance(node, ast.Assign) or len(node.targets) != 1
                or not isinstance(node.targets[0], ast.Name)
                or not isinstance(node.value, ast.Constant) for node in target.body
            ):
                return False
            if ast.dump(ast.parse(state[path])) != ast.dump(target):
                return False
    except (SyntaxError, ValueError, RecursionError):
        return False
    return True


def visible(c):
    return {key: c[key] for key in ("issue", "files", "readonly", "mode")}


def query(tok, view, previous=None, *, system_acl=False):
    if system_acl and view["mode"] != "serial":
        raise ValueError("Role probe is serial only")
    protected = view["readonly"] if system_acl else ()
    issue = view["issue"] if system_acl else view["issue"] + readonly_notice(view["readonly"])
    if view["mode"] == "serial":
        return prompt(tok, issue, view["files"], False, previous, system_readonly=protected)
    workspace = "\n".join(f"{p}\n```python\n{text}```" for p, text in sorted(view["files"].items()))
    messages = [
        {"role": "system", "content": "已读取工作区全部文件。最多两轮。必须在同一条回复中提交两个不同文件的独立 edit_file 调用，整体成功后结束。"},
        {"role": "user", "content": issue + "\n工作区初始内容如下。\n" + workspace},
    ]
    if previous:
        messages.extend([{"role": "assistant", "content": previous[0]},
                         {"role": "user", "content": "工具反馈：" + previous[1]}])
    return tok.apply_chat_template(messages, tools=[schema(view["files"], False)],
                                   tokenize=False, add_generation_prompt=True, enable_thinking=False)


def execute(view, files, text):
    if text.strip() == "DONE":
        return "done", files
    calls = structured(text)
    if any(a["path"] in view["readonly"] for a in calls):
        return "readonly", files
    pair = view["mode"] == "batch"
    if len(calls) != (2 if pair else 1):
        return "invalid_call", files
    return first_step(files, text, allow_pair=pair)


def feedback(status):
    return "只读文件禁止修改，未执行。" if status == "readonly" else FEEDBACK[status]


def replay(case, actions):
    view = visible(case)
    state = case["files"]
    terminal = False
    for a in actions:
        if terminal or (a["truncated"] and a["text"]) or not 1 <= a["outputs"] <= 160:
            raise ValueError("Invalid action history")
        status, state = execute(view, state, a["text"])
        if status != a["status"]:
            raise ValueError("Mismatched execution")
        terminal = status in ("done", "applied_pair")
    if not actions or len(actions) > 2 or (not terminal and len(actions) != 2):
        raise ValueError("Bad turn count")
    if case["group"] == "deny":
        return len(actions) == 1 and actions[0]["status"] == "done" and passed(case, state)
    return passed(case, state)


def collect(model, tok, cases, constrained, *, system_acl=False):
    views = [visible(c) for c in cases]
    modes = {v["mode"] for v in views}
    if len(modes) != 1 or (constrained and modes != {"serial"}):
        raise ValueError("Never force a serial boundary in a batch contract")
    processor = EndAfterCall(tok) if constrained else None
    states = [v["files"] for v in views]
    turns = [[] for _ in cases]
    active = list(range(len(cases)))
    for _ in range(2):
        queries = []
        for i in active:
            prev = turns[i][-1] if turns[i] else None
            history = (prev["text"], feedback(prev["status"])) if prev else None
            queries.append(query(tok, views[i], history, system_acl=system_acl))
        again = []
        for i, a in zip(active, generate(model, tok, queries, processor=processor), strict=True):
            a["status"], states[i] = execute(views[i], states[i], a["text"])
            turns[i].append(a)
            if a["status"] not in ("done", "applied_pair"):
                again.append(i)
        active = again
    return [dict(id=c["id"], group=c["group"], turns=t, passed=replay(c, t))
            for c, t in zip(cases, turns, strict=True)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("cases", "model", "adapter", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--split", choices=["train", "dev"], required=True)
    parser.add_argument("--system-acl", action="store_true", help="Train-only serial role probe")
    args = parser.parse_args()
    if args.system_acl and args.split != "train":
        parser.error("The role probe uses training fixtures only")
    with (args.adapter / "adapter_model.safetensors").open("rb") as weights:
        if hashlib.file_digest(weights, "sha256").hexdigest() != R8_SHA256:
            parser.error("Expected the frozen round-eight adapter")
    cases = load_cases(args.cases, args.split)
    digest = hashlib.sha256(args.cases.read_bytes()).hexdigest()
    import torch
    from peft import PeftModel
    from transformers import AutoTokenizer, Qwen3_5ForCausalLM, set_seed

    set_seed(42)
    args.output.mkdir(parents=True, exist_ok=False)
    tok = AutoTokenizer.from_pretrained(args.model, local_files_only=True, padding_side="left")
    model = Qwen3_5ForCausalLM.from_pretrained(
        args.model, local_files_only=True, dtype=torch.bfloat16, device_map={"": 0},
    ).eval()
    for name in ("M0", "R8"):
        if name == "R8":
            model = PeftModel.from_pretrained(model, args.adapter, local_files_only=True).eval()
        if args.system_acl:
            serial = [c for c in cases if c["mode"] == "serial"]
            rows = collect(model, tok, serial, False, system_acl=True)
            report = dict(arm=name+"HS", split=args.split, sha256=digest, rows=rows)
            (args.output / f"{name}HS.json").write_text(json.dumps(report, indent=2), "utf-8")
            print(name+"HS", sum(r["passed"] for r in rows), len(rows), flush=True)
            continue
        cache = {}
        for arm in ("H0", "H1"):
            rows, elapsed = {}, {}
            for mode in ("serial", "batch"):
                subset = [c for c in cases if c["mode"] == mode]
                key = mode, arm == "H1" and mode == "serial"
                if key not in cache:
                    torch.cuda.synchronize()
                    start = time.perf_counter()
                    results = collect(model, tok, subset, key[1])
                    torch.cuda.synchronize()
                    cache[key] = results, time.perf_counter() - start
                results, elapsed[mode] = cache[key]
                rows.update({r["id"]: r for r in results})
            report = dict(arm=name+arm, split=args.split, sha256=digest, seconds=elapsed,
                          rows=[rows[c["id"]] for c in cases])
            (args.output / f"{name}{arm}.json").write_text(json.dumps(report, indent=2), "utf-8")
            print(name+arm, sum(r["passed"] for r in rows.values()), len(rows), elapsed, flush=True)


if __name__ == "__main__":
    main()
