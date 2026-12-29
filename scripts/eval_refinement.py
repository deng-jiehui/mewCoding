"""Generate CodeXGLUE Small dev predictions without opening the reference file."""

import argparse
import hashlib
import json
import os
from pathlib import Path

SOURCE_SHA = "e83a0c524cdce5a4492dfe0c9bc7d642aa5ed267ddbae5ffd1e563fe54cae6b8"


def examples(source: Path, start: int = 1, count: int = 16):
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SOURCE_SHA:
        raise ValueError("Expected pinned CodeXGLUE Small validation inputs")
    rows = raw.decode("utf-8").splitlines()
    if start < 1 or count < 1 or start + count - 1 > len(rows):
        raise ValueError("Invalid 1-based validation range")
    return rows[start - 1:start - 1 + count]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("source", "model", "adapter", "output"):
        parser.add_argument("--" + option, type=Path, required=True)
    parser.add_argument("--start", type=int, default=1, help="First validation line, one-based")
    parser.add_argument("--count", type=int, default=16)
    parser.add_argument("--control", type=Path, help="Optional GRPO-only adapter")
    args = parser.parse_args()
    rows = examples(args.source, args.start, args.count)
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["USE_HUB_KERNELS"] = "0"
    import torch
    from peft import PeftModel
    from transformers import AutoTokenizer, Qwen3_5ForCausalLM, set_seed

    args.output.mkdir(parents=True, exist_ok=False)
    tok = AutoTokenizer.from_pretrained(args.model, local_files_only=True, padding_side="left")
    set_seed(42)
    model = Qwen3_5ForCausalLM.from_pretrained(
        args.model, local_files_only=True, dtype=torch.bfloat16, device_map={"": 0},
    ).eval()
    prompts = [
        tok.apply_chat_template(
            [{"role": "user", "content": (
                "Fix the bug in this abstracted Java method. Preserve placeholder names and "
                "space-separated token format. Output only the corrected method on one line.\n"
                + row.strip()
            )}], tokenize=False, add_generation_prompt=True, enable_thinking=False,
        ) for row in rows
    ]
    with torch.inference_mode():
        labels = ["base", "adapter"]
        if args.control:
            labels.append("control")
        for label in labels:
            if label == "adapter":
                model = PeftModel.from_pretrained(model, args.adapter, local_files_only=True).eval()
            elif label == "control":
                model.load_adapter(args.control, adapter_name="control", local_files_only=True)
                model.set_adapter("control")
                model.eval()
            predictions = []
            lengths = []
            for start in range(0, len(prompts), 4):
                batch = tok(prompts[start:start + 4], padding=True, return_tensors="pt").to(model.device)
                output = model.generate(
                    **batch, do_sample=False, max_new_tokens=160,
                    pad_token_id=tok.pad_token_id, eos_token_id=tok.eos_token_id,
                )
                for ids in output[:, batch.input_ids.shape[1]:].tolist():
                    done = tok.eos_token_id in ids
                    end = ids.index(tok.eos_token_id) if done else len(ids)
                    lengths.append(end + int(done))
                    text = tok.decode(ids[:end]) if done else ""
                    predictions.append(" ".join(text.splitlines()).strip())
            (args.output / f"{label}.txt").write_text("\n".join(predictions) + "\n", encoding="utf-8")
            (args.output / f"{label}.json").write_text(json.dumps(lengths), encoding="utf-8")
            print(label, len(predictions), sum(lengths), flush=True)


if __name__ == "__main__":
    main()
