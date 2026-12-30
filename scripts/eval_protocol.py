"""Compare serial edit feedback, native Qwen history and single-call decoding."""

import argparse
import hashlib
import json
from copy import deepcopy
from pathlib import Path

from mewcode.training.edits import parse_edit
from mewcode.training.workspace import FEEDBACK, load_cases, passes, prompt, step
from scripts.eval_workspace import generate, rollout, saved_serial


def structured(text):
    """Only recognize complete edit_file calls. Parsing does not authorize execution."""
    parts = text.strip().split("</tool_call>\n<tool_call>")
    if not 1 <= len(parts) <= 2:
        return []
    calls = []
    for index, part in enumerate(parts):
        call = ("<tool_call>" if index else "") + part
        if index + 1 < len(parts):
            call += "</tool_call>"
        args = parse_edit(call)
        if args is None or call.count("<tool_call>") != 1 or call.count("</tool_call>") != 1:
            return []
        calls.append(args)
    return calls


def classify(action):
    if action["truncated"]:
        return "truncated"
    if action["text"].strip() == "DONE":
        return "done"
    return {0: "malformed", 1: "single", 2: "multiple"}[len(structured(action["text"]))]


def diagnostic(action):
    status = action["status"]
    if status == "applied":
        return FEEDBACK[status]
    reason = FEEDBACK[status]
    if status == "invalid_call":
        reason = {
            "multiple": "本轮包含两个工具调用，每轮只允许一个。两个调用均未执行。",
            "truncated": "回复达到长度上限，调用不完整，未修改文件。",
        }.get(classify(action), "调用格式无效，未修改文件。")
    return reason + "仅剩一次机会，请只提交一个完整的 edit_file 调用。"


class EndAfterCall:
    """Force EOS immediately after Qwen's atomic close tag. Never repair the output."""

    def __init__(self, tok):
        ids = tok.encode("</tool_call>", add_special_tokens=False)
        if len(ids) != 1 or tok.decode(ids, skip_special_tokens=False) != "</tool_call>":
            raise ValueError("Expected an atomic Qwen tool closing tag")
        self.close = ids[0]
        self.eos = tok.eos_token_id
        if not isinstance(self.eos, int) or self.eos == self.close:
            raise ValueError("Missing or ambiguous EOS")

    def __call__(self, input_ids, scores):
        mask = input_ids[:, -1] == self.close
        scores[mask] = float("-inf")
        scores[mask, self.eos] = 0
        return scores


def branch(model, tok, cases, baseline, arm):
    """HE and HN replay H0 round one. HC changes decoding alone on both turns."""
    if arm not in ("HE", "HN", "HC"):
        raise ValueError(arm)
    processor = EndAfterCall(tok) if arm == "HC" else None
    rows = []
    states = [c["files"] for c in cases]
    if processor:
        queries = [prompt(tok, c["issue"], c["files"], False) for c in cases]
        first = list(generate(model, tok, queries, processor=processor))
    else:
        first = [deepcopy(r["turns"][0]) for r in baseline]
    active, queries = [], []
    for i, (case, action, old) in enumerate(zip(cases, first, baseline, strict=True)):
        if case["id"] != old["id"]:
            raise ValueError("Task order mismatch")
        status, states[i] = step(states[i], action["text"])
        if not processor and status != action["status"]:
            raise ValueError("Baseline replay mismatch")
        action["status"] = status
        row = dict(id=case["id"], group=case["group"], turns=[action], fallback=False,
                   native=False)
        rows.append(row)
        if status == "done":
            continue
        calls = structured(action["text"]) if arm == "HN" else []
        row["native"] = bool(calls)
        feedback = FEEDBACK[status] if processor else diagnostic(action)
        if not processor and not calls and feedback == FEEDBACK[status]:
            last = deepcopy(old["turns"][1])
            actual, states[i] = step(states[i], last["text"])
            if actual != last["status"]:
                raise ValueError("Second action mismatch")
            row["turns"].append(last)
            continue
        active.append(i)
        queries.append(prompt(tok, case["issue"], case["files"], False,
                              (action["text"], feedback), native_calls=calls))
    for i, action in zip(active, generate(model, tok, queries, processor=processor), strict=True):
        action["status"], states[i] = step(states[i], action["text"])
        rows[i]["turns"].append(action)
    for row, case, files in zip(rows, cases, states, strict=True):
        row["passed"] = passes(files, case["checks"])
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("cases", "model", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--split", choices=["train", "dev"], required=True)
    parser.add_argument("--reuse-serial", type=Path)
    parser.add_argument("--adapter", type=Path)
    parser.add_argument("--control", type=Path)
    parser.add_argument("--serial-pair", action="store_true", help="Only H0 and HC")
    args = parser.parse_args()
    if args.split == "train" and (args.reuse_serial or args.adapter or args.control):
        parser.error("Collect training diagnostics only from the base model")
    if args.control and not args.adapter:
        parser.error("Control requires adapter")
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
    models = ["M0"] + (["M1"] if args.adapter else []) + (["MC"] if args.control else [])
    for name in models:
        if name == "M1":
            model = PeftModel.from_pretrained(model, args.adapter, local_files_only=True).eval()
        if name == "MC":
            model.load_adapter(args.control, adapter_name="control", local_files_only=True)
            model.set_adapter("control")
            model.eval()
        base = (saved_serial(args.reuse_serial, name + "H0", digest, cases) if args.reuse_serial
                else rollout(model, tok, cases, False))
        variants = ("H0", "HC") if args.serial_pair else ("H0", "HE", "HN", "HC")
        for variant in variants:
            rows = base if variant == "H0" else branch(model, tok, cases, base, variant)
            report = dict(arm=name + variant, split=args.split, sha256=digest, rows=rows)
            (args.output / f"{name}{variant}.json").write_text(json.dumps(report, indent=2), "utf-8")
            print(name + variant, sum(r["passed"] for r in rows), len(rows), flush=True)


if __name__ == "__main__":
    main()
