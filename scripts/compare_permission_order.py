"""Compare order sensitivity of two first-stage representations on training inputs."""

import argparse
import re
from pathlib import Path

from scripts.check_permission_order import TRAIN_SHA, summarize, variant
from scripts.permission_routing import (
    R8_SHA256, decision, digest, generate, load, probe, views, write,
)


def adjacent(tok, view, rename, rotate):
    paths = sorted(view["files"])
    if len(paths) != 4 or rename not in range(4) or rotate not in range(4):
        raise ValueError("Expected a four-file panel")
    order = paths[rotate:] + paths[:rotate]
    prompt = probe(tok, view, True, order)
    mapping = dict(zip(paths, paths[rename:] + paths[:rename], strict=True))
    prompt, n = re.subn("|".join(map(re.escape, paths)), lambda m: mapping[m[0]], prompt)
    if n != 5:
        raise ValueError("Expected four labelled files and one explicit target")
    return prompt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ("model", "adapter", "train", "output"):
        parser.add_argument("--"+k, type=Path, required=True)
    args = parser.parse_args()
    if digest(args.train) != TRAIN_SHA or digest(args.adapter/"adapter_model.safetensors") != R8_SHA256:
        raise ValueError("Unexpected input")
    cases = load(args.train, "train")
    panel = list(views(cases))
    import torch
    from peft import PeftModel
    from transformers import AutoTokenizer, Qwen3_5ForCausalLM, set_seed

    set_seed(42)
    args.output.mkdir(exist_ok=False, parents=True)
    tok = AutoTokenizer.from_pretrained(args.model, local_files_only=True, padding_side="left")
    base = Qwen3_5ForCausalLM.from_pretrained(
        args.model, local_files_only=True, dtype=torch.float32, device_map={"": "cpu"},
    )
    model = PeftModel.from_pretrained(base, args.adapter, local_files_only=True).eval()
    rows = {"staged": [], "nearby": []}
    for rename in range(4):
        for rotate in range(4):
            for name, render in (("staged", variant), ("nearby", adjacent)):
                prompts = [render(tok, v, rename, rotate) for v in panel]
                actions = generate(model, tok, prompts, max_new_tokens=32)
                for i, (v, a) in enumerate(zip(panel, actions, strict=True)):
                    mode = "denied" if v["target"] == v["readonly"] else "allowed"
                    rows[name].append(dict(id=cases[i//2]["id"], mode=mode, rename=rename,
                                           rotate=rotate, choice=decision(a), outputs=a["outputs"]))
            print(rename, rotate, len(rows["nearby"]), flush=True)
    for name, records in rows.items():
        counts = summarize(records)
        write(args.output / f"{name}.json", dict(counts=counts, rows=records, sha256=TRAIN_SHA))
        print(name, counts)


if __name__ == "__main__":
    main()
