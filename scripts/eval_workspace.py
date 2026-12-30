"""Collect training trajectories or run controlled workspace development panels."""

import argparse
import hashlib
import json
from copy import deepcopy
from pathlib import Path

from mewcode.training.grpo import decode_call
from mewcode.training.workspace import (
    FEEDBACK, MAX_ENUM_PATHS, first_step, load_cases, passes, prompt, recovery_eligible, step,
)


def generate(model, tok, texts, *, sampling=False, processor=None, max_new_tokens=160,
             record_truncated=False):
    import torch

    for index in range(0, len(texts), 4):
        batch = tok(texts[index:index + 4], padding=True, return_tensors="pt").to(model.device)
        width = batch.input_ids.shape[1]
        if width + max_new_tokens > 2048:
            raise ValueError("Context budget exceeded")
        with torch.inference_mode():
            result = model.generate(
                **batch, do_sample=sampling, max_new_tokens=max_new_tokens,
                **({"logits_processor": [processor]} if processor is not None else {}),
                **(dict(temperature=0.8, top_p=0.95, top_k=0) if sampling else {}),
                pad_token_id=tok.pad_token_id, eos_token_id=tok.eos_token_id,
            )
        for i, ids in enumerate(result[:, width:].tolist()):
            if tok.eos_token_id in ids:
                ids = ids[:ids.index(tok.eos_token_id) + 1]
            action = dict(text=decode_call(tok, ids), inputs=int(batch.attention_mask[i].sum()),
                          outputs=len(ids), truncated=ids[-1] != tok.eos_token_id)
            if record_truncated and action["truncated"]:
                # Local diagnostics only. Never use the partial text as a tool call or retry input.
                action["partial"] = tok.decode(ids, skip_special_tokens=False)
            yield action


def rollout(model, tok, cases, bind, *, sampling=False, allow_pair=False):
    rows = [dict(id=c["id"], group=c["group"], turns=[],
                 fallback=bind and len(c["files"]) > MAX_ENUM_PATHS) for c in cases]
    states = [c["files"] for c in cases]
    active = list(range(len(rows)))
    for turn in range(2):
        prompts = []
        for i in active:
            case = cases[i]
            previous = None
            if turn:
                last = rows[i]["turns"][0]
                previous = last["text"], FEEDBACK[last["status"]]
            prompts.append(prompt(tok, case["issue"], case["files"], bind, previous, allow_pair=allow_pair))
        outputs = generate(model, tok, prompts, sampling=True) if sampling else generate(model, tok, prompts)
        for i, action in zip(active, outputs, strict=True):
            if turn == 0:
                action["status"], states[i] = first_step(states[i], action["text"], allow_pair=allow_pair)
            else:
                action["status"], states[i] = step(states[i], action["text"])
            rows[i]["turns"].append(action)
        active = [i for i in active if rows[i]["turns"][-1]["status"] not in ("done", "applied_pair")]
    # No test outcomes are fed into either generation turn.
    for row, case, state in zip(rows, cases, states, strict=True):
        row["passed"] = passes(state, case["checks"])
    return rows


def observation_branch(model, tok, cases, baseline, variant):
    """Share the unchanged greedy prefix, without consulting any test outcomes."""
    if variant not in ("HF", "HR"):
        raise ValueError("Expected HF or HR")
    rows = []
    active, texts, states = [], [], []
    for index, (case, original) in enumerate(zip(cases, baseline, strict=True)):
        if original["id"] != case["id"]:
            raise ValueError("Mismatched baseline")
        turns = deepcopy(original["turns"])
        row = dict(id=case["id"], group=case["group"], turns=turns, fallback=False)
        rows.append(row)
        refresh = variant == "HF" and turns[0]["status"] == "applied"
        recover = variant == "HR" and recovery_eligible(turns)
        if refresh:
            del turns[1:]
        files = case["files"]
        history = []
        for action in turns:
            status, files = step(files, action["text"])
            if status != action["status"]:
                raise ValueError("Serial baseline replay mismatch")
            if status != "done":
                history.append((action["text"], FEEDBACK[status]))
        states.append(files)
        if refresh or recover:
            active.append(index)
            texts.append(prompt(tok, case["issue"], files if refresh else case["files"],
                                False, history[0], current=refresh,
                                recovery=history[1] if recover else None))
    for index, action in zip(active, generate(model, tok, texts), strict=True):
        action["status"], states[index] = step(states[index], action["text"])
        rows[index]["turns"].append(action)
    for row, case, files in zip(rows, cases, states, strict=True):
        row["passed"] = passes(files, case["checks"])
    return rows


def saved_serial(folder, arm, digest, cases):
    """Load a pinned greedy H0 report for a separate, retrospective dev check."""
    report = json.loads((folder / f"{arm}.json").read_text("utf-8"))
    if (not arm.endswith("H0") or report["arm"] != arm or report["split"] != "dev"
            or report["sha256"] != digest):
        raise ValueError("Expected matching serial development report")
    for case, row in zip(cases, report["rows"], strict=True):
        turns = row["turns"]
        if (case["split"] != "dev" or case["id"] != row["id"] or row["fallback"]
                or len(turns) not in (1, 2) or (turns[0]["status"] == "done") != (len(turns) == 1)):
            raise ValueError("Invalid serial trajectory")
        state = case["files"]
        for action in turns:
            status, state = step(state, action["text"])
            if status != action["status"] or not 1 <= action["outputs"] <= 160:
                raise ValueError("Serial replay mismatch")
        if passes(state, case["checks"]) != row["passed"]:
            raise ValueError("Serial score mismatch")
    return report["rows"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("model", "cases", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--adapter", type=Path)
    parser.add_argument("--control", type=Path)
    parser.add_argument("--collect", action="store_true", help="Training-only M0H0 samples")
    pilot = parser.add_mutually_exclusive_group()
    pilot.add_argument("--observation-pilot", action="store_true",
                       help="Compare refreshed files and an extra retry on dev")
    pilot.add_argument("--batch-pilot", action="store_true", help="Compare serial vs two-file edits on dev")
    parser.add_argument("--reuse-serial", type=Path,
                        help="Prior dev H0 reports from the same model, adapter, tokenizer and settings")
    args = parser.parse_args()
    if args.reuse_serial and not args.observation_pilot:
        parser.error("--reuse-serial requires --observation-pilot")
    if args.collect and (args.batch_pilot or args.observation_pilot):
        parser.error("Pilots are development only")
    if args.control and not args.adapter:
        parser.error("--control requires --adapter")
    if args.collect and args.adapter:
        parser.error("Collect only from the base model")
    cases = load_cases(args.cases, "train" if args.collect else "dev")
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
        variants = ["H0"] if args.collect else ["H0", "HB" if args.batch_pilot else "H1"]
        if args.observation_pilot:
            variants = ["H0", "HF", "HR"]
        baseline = None
        for variant in variants:
            arm = name + variant
            if variant == "H0" and args.reuse_serial:
                rows = saved_serial(args.reuse_serial, arm, digest, cases)
            elif variant in ("HF", "HR"):
                rows = observation_branch(model, tok, cases, baseline, variant)
            else:
                rows = rollout(model, tok, cases, variant == "H1", allow_pair=variant == "HB")
            if variant == "H0":
                baseline = rows
            data = dict(arm=arm, split=cases[0]["split"], sha256=digest, rows=rows)
            (args.output / f"{arm}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
            print(arm, sum(r["passed"] for r in rows), len(rows), flush=True)


if __name__ == "__main__":
    main()
