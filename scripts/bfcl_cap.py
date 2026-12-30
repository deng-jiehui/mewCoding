"""Revisit the union of truncated native BFCL calls. Never execute predictions."""

import argparse
import hashlib
import json
from pathlib import Path

from scripts.eval_bfcl_protocol import decode, inputs, render
from scripts.eval_workspace import generate


def read(path):
    return json.loads(path.read_text("utf-8"))


def panel(root):
    tasks = []
    old = {"M0": [], "R8": []}
    for folder, extension, names in ((root, False, ("predicted", "round-08")),
                                     (root / "next", True, ("M0", "R8"))):
        tasks.extend(inputs(folder / "parallel.jsonl", "parallel", extension))
        for key, name in zip(old, names, strict=True):
            old[key].extend(read(folder / name / "parallel-native.json"))
            if any(r["truncated"] for r in read(folder / name / "simple_python-native.json")):
                raise ValueError("Unexpected truncation outside parallel")
    selected = []
    for i, (case, left, right) in enumerate(zip(tasks, *old.values(), strict=True)):
        for row in (left, right):
            if row["id"] != case["id"] or (row["truncated"] and (row["text"] or row["outputs"] != 160)):
                raise ValueError("Mismatched 160-token baseline")
        if left["truncated"] or right["truncated"]:
            selected.append(i)
    if selected != [6, 8, 10, 14, 19, 22, 33, 43, 46]:
        raise ValueError("Unexpected cohort")
    return tasks, old, selected


def predict(args, tasks, old, selected):
    import torch
    from peft import PeftModel
    from transformers import AutoTokenizer, Qwen3_5ForCausalLM, set_seed
    from scripts.eval_contracts import R8_SHA256

    with (args.adapter / "adapter_model.safetensors").open("rb") as weights:
        if hashlib.file_digest(weights, "sha256").hexdigest() != R8_SHA256:
            raise ValueError("Expected R8")
    set_seed(42)
    args.output.mkdir(parents=True, exist_ok=False)
    tok = AutoTokenizer.from_pretrained(args.model, local_files_only=True, padding_side="left")
    model = Qwen3_5ForCausalLM.from_pretrained(
        args.model, local_files_only=True, dtype=torch.bfloat16, device_map={"": 0},
    ).eval()
    for key in old:
        if key == "R8":
            model = PeftModel.from_pretrained(model, args.adapter, local_files_only=True).eval()
        result = []
        # Keep original left padding and batch neighbours. Only score selected IDs.
        for offset in sorted({i // 4 * 4 for i in selected}):
            batch = tasks[offset:offset+4]
            prompts = [render(tok, c) for c in batch]
            for i, row in enumerate(generate(model, tok, prompts, max_new_tokens=256), offset):
                prev = old[key][i]
                if (row["inputs"] != prev["inputs"] or (prev["truncated"] and row["outputs"] <= 160)
                        or (not prev["truncated"] and row["text"] != prev["text"])):
                    raise ValueError("Baseline mismatch at " + prev["id"])
                if i in selected:
                    calls = decode(row["text"], tasks[i]["function"][0])
                    result.append(dict(id=prev["id"], calls=calls, **row))
                    print(key, prev["id"], row["outputs"], len(calls), not row["truncated"], flush=True)
        (args.output / f"{key}.json").write_text(json.dumps(result), "utf-8")


def audit(args, tasks, old, selected):
    from bfcl_eval.constants.enums import Language
    from bfcl_eval.eval_checker.ast_eval.ast_checker import ast_checker
    from scripts.score_bfcl_protocol import ANSWERS, EXTENSION_ANSWERS, score

    refs = []
    for folder, digest in [(args.answers, ANSWERS), (args.answers / "next", EXTENSION_ANSWERS)]:
        lines = (folder / "parallel.jsonl").read_text("utf-8").splitlines()
        if hashlib.sha256("\n".join(lines).encode()).hexdigest() != digest["parallel"]:
            raise ValueError("Mismatched references")
        refs.extend(map(json.loads, lines))
    for key in old:
        for cap, rows in [(160, [old[key][i] for i in selected]), (256, read(args.output / f"{key}.json"))]:
            for i, row in zip(selected, rows, strict=True):
                if not 1 <= row["outputs"] <= cap or (row["truncated"] and row["outputs"] != cap):
                    raise ValueError("Unexpected generation length")
                result = score([tasks[i]], [row], [refs[i]], "parallel", ast_checker, Language.PYTHON, "local")
                print(json.dumps(dict(model=key, cap=cap, id=row["id"], tokens=row["outputs"],
                                      eos=not row["truncated"], calls=len(row["calls"]),
                                      passed=bool(result["passed"]))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model", type=Path)
    parser.add_argument("--adapter", type=Path)
    parser.add_argument("--answers", type=Path)
    args = parser.parse_args()
    if args.answers:
        if args.model or args.adapter:
            parser.error("Score in a separate process")
        audit(args, *panel(args.data))
    elif args.model and args.adapter:
        predict(args, *panel(args.data))
    else:
        parser.error("Use model and adapter for prediction, or answers for scoring")


if __name__ == "__main__":
    main()
