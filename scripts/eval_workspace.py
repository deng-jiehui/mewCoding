"""Collect training trajectories or run a matched two-turn workspace panel."""

import argparse
import hashlib
import json
from pathlib import Path

from mewcode.training.grpo import decode_call
from mewcode.training.workspace import FEEDBACK, MAX_ENUM_PATHS, load_cases, passes, prompt, step


def generate(model, tok, texts, *, sampling=False):
    import torch

    for index in range(0, len(texts), 4):
        batch = tok(texts[index:index + 4], padding=True, return_tensors="pt").to(model.device)
        width = batch.input_ids.shape[1]
        if width + 160 > 2048:
            raise ValueError("Context budget exceeded")
        with torch.inference_mode():
            result = model.generate(
                **batch, do_sample=sampling, max_new_tokens=160,
                **(dict(temperature=0.8, top_p=0.95, top_k=0) if sampling else {}),
                pad_token_id=tok.pad_token_id, eos_token_id=tok.eos_token_id,
            )
        for i, ids in enumerate(result[:, width:].tolist()):
            if tok.eos_token_id in ids:
                ids = ids[:ids.index(tok.eos_token_id) + 1]
            yield dict(text=decode_call(tok, ids), inputs=int(batch.attention_mask[i].sum()),
                       outputs=len(ids), truncated=ids[-1] != tok.eos_token_id)


def rollout(model, tok, cases, bind, *, sampling=False):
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
            prompts.append(prompt(tok, case["issue"], case["files"], bind, previous))
        outputs = generate(model, tok, prompts, sampling=True) if sampling else generate(model, tok, prompts)
        for i, action in zip(active, outputs, strict=True):
            action["status"], states[i] = step(states[i], action["text"])
            rows[i]["turns"].append(action)
        active = [i for i in active if rows[i]["turns"][-1]["status"] != "done"]
    # No test outcomes are fed into either generation turn.
    for row, case, state in zip(rows, cases, states, strict=True):
        row["passed"] = passes(state, case["checks"])
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("model", "cases", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--adapter", type=Path)
    parser.add_argument("--control", type=Path)
    parser.add_argument("--collect", action="store_true", help="Training-only M0H0 samples")
    args = parser.parse_args()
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
        for bind in ([False] if args.collect else [False, True]):
            arm = name + ("H1" if bind else "H0")
            rows = rollout(model, tok, cases, bind)
            data = dict(arm=arm, split=cases[0]["split"], sha256=digest, rows=rows)
            (args.output / f"{arm}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
            print(arm, sum(r["passed"] for r in rows), len(rows), flush=True)


if __name__ == "__main__":
    main()
