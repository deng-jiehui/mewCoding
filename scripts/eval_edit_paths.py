"""Measure path confusion on paired, held-out single-file edits."""

import argparse
import json
from pathlib import Path

from mewcode.training.edits import edit_prompt, parse_edit, verify
from mewcode.training.grpo import decode_call, load_splits, read_tasks


def held_out(data, dev):
    known = [task for split in load_splits(data) for task in split]
    tasks = read_tasks(dev)
    if len({t.path for t in tasks}) != len(tasks):
        raise ValueError("Duplicate development paths")
    if ({t.path for t in tasks} & {t.path for t in known}
            or {t.source for t in tasks} & {t.source for t in known}):
        raise ValueError("Development panel overlaps prior tasks")
    return tasks


def paired_prompt(tok, task, trace, bind):
    issue = task.instruction
    if trace:
        issue += f'\nTraceback (most recent call last):\n  File "/opt/site-packages/app/{task.path}", line 2'
    return edit_prompt(tok, task.path, issue, task.source, bind_path=bind)


def outcome(task, text):
    if not text:
        return "empty_or_truncated"
    args = parse_edit(text)
    if not args:
        return "invalid_call"
    if args["path"] != task.path:
        return "wrong_path"
    return "solved" if verify(task, text) else "failed_edit"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "dev", "model", "adapter", "control", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    tasks = held_out(args.data, args.dev)

    import torch
    from peft import PeftModel
    from transformers import AutoTokenizer, Qwen3_5ForCausalLM, set_seed

    args.output.mkdir(parents=True, exist_ok=False)
    set_seed(42)
    tok = AutoTokenizer.from_pretrained(args.model, local_files_only=True, padding_side="left")
    model = Qwen3_5ForCausalLM.from_pretrained(
        args.model, local_files_only=True, dtype=torch.bfloat16, device_map={"": 0},
    ).eval()
    for label in ("base", "control", "adapter"):
        if label == "control":
            model = PeftModel.from_pretrained(model, args.control, local_files_only=True).eval()
        elif label == "adapter":
            model.load_adapter(args.adapter, adapter_name="warm_grpo", local_files_only=True)
            model.set_adapter("warm_grpo")
            model.eval()
        for harness in ("H0", "H3"):
            rows = []
            for trace in (False, True):
                for start in range(0, len(tasks), 4):
                    batch = tasks[start:start + 4]
                    prompts = [paired_prompt(tok, t, trace, harness == "H3") for t in batch]
                    inputs = tok(prompts, padding=True, return_tensors="pt").to(model.device)
                    width = inputs.input_ids.shape[1]
                    if width + 160 > 2048:
                        raise ValueError("Input too long")
                    with torch.inference_mode():
                        generated = model.generate(
                            **inputs, do_sample=False, max_new_tokens=160,
                            pad_token_id=tok.pad_token_id, eos_token_id=tok.eos_token_id,
                        )
                    for i, task in enumerate(batch):
                        ids = generated[i, width:].tolist()
                        if tok.eos_token_id in ids:
                            ids = ids[:ids.index(tok.eos_token_id) + 1]
                        text = decode_call(tok, ids)
                        rows.append(dict(path=task.path, trace=trace, output=text,
                                         status=outcome(task, text), output_tokens=len(ids),
                                         input_tokens=inputs.attention_mask[i].sum().item()))
            name = f"{label}-{harness}"
            (args.output / f"{name}.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
            print(name, sum(row["status"] == "solved" for row in rows), len(rows), flush=True)


if __name__ == "__main__":
    main()
