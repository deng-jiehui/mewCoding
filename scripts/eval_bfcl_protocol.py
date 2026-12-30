"""Tool selection diagnostic only. Never invoke generated calls or open answers."""

import argparse
import hashlib
import json
import re
import time
from copy import deepcopy
from pathlib import Path

from scripts.eval_protocol import EndAfterCall
from scripts.eval_workspace import generate

# First 16 input lines of each file, joined with LF and no trailing newline.
REVISION = "6ea57973c7a6097fd7c5915698c54c17c5b1b6c8"
DIGESTS = {
    "simple_python": "c045fada27948378a862d376f1aec292a7513b4b8ab5abf0709eec7f3ba53e7b",
    "parallel": "46941427a1d344062c636f774704d1aa730d4ddaae5d22f0d22dde8622928aa0",
}
EXTENSION = {
    "simple_python": "3f2a10838b4ecc5bc18ebb8b86e705330c2298150338bd70987dfe813365dc96",
    "parallel": "db1b3a03f2aaadcab97142b443909d618c49f53d4cea7041323a8bb4244fe709",
}
CALL = re.compile(r"<tool_call>\n<function=([\w.]+)>\n(.*?)</function>\n</tool_call>", re.S)
PARAM = re.compile(r"<parameter=(\w+)>\n(.*?)\n</parameter>\n", re.S)


def inputs(path, category, extension=False):
    # Each named directory contains just its slice of the pinned input.
    start, stop, digests = (16, 48, EXTENSION) if extension else (0, 16, DIGESTS)
    raw = "\n".join(path.read_text("utf-8").splitlines())
    if hashlib.sha256(raw.encode()).hexdigest() != digests[category]:
        raise ValueError("Unexpected BFCL input slice")
    rows = [json.loads(line) for line in raw.splitlines()]
    if [r["id"] for r in rows] != [f"{category}_{i}" for i in range(start, stop)]:
        raise ValueError("Unexpected task IDs")
    return rows


def decode(text, schema):
    """Parse strings and JSON data only. Reject malformed or extra content."""
    results = []
    text = text.strip()
    while text:
        call = CALL.match(text)
        if not call or call[1] != schema["name"]:
            return []
        body = call[2]
        args = {}
        while body:
            param = PARAM.match(body)
            if not param or param[1] in args or "<parameter=" in param[2]:
                return []
            key, value = param.groups()
            kind = schema["parameters"]["properties"].get(key, {}).get("type")
            if not kind:
                return []
            if kind != "string":
                try:
                    value = json.loads(value)
                except (ValueError, RecursionError):
                    return []
            args[key] = value
            body = body[param.end():]
        results.append({call[1]: args})
        text = text[call.end():].lstrip()
    return results


def render(tok, case):
    func, = deepcopy(case["function"])
    types = {"dict": "object", "float": "number"}
    params = func["parameters"]
    for spec in [params, *params["properties"].values()]:
        spec["type"] = types.get(spec["type"], spec["type"])
    return tok.apply_chat_template(
        case["question"][0], tools=[dict(type="function", function=func)],
        tokenize=False, enable_thinking=False, add_generation_prompt=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("model", "data", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--adapter", type=Path)
    parser.add_argument("--extension", action="store_true", help="IDs 16 through 47, native only")
    args = parser.parse_args()
    cases = {k: inputs(args.data / f"{k}.jsonl", k, args.extension) for k in DIGESTS}
    import torch
    from transformers import AutoTokenizer, Qwen3_5ForCausalLM, set_seed

    set_seed(42)
    args.output.mkdir(parents=True, exist_ok=False)
    tok = AutoTokenizer.from_pretrained(args.model, local_files_only=True, padding_side="left")
    model = Qwen3_5ForCausalLM.from_pretrained(
        args.model, local_files_only=True, dtype=torch.bfloat16, device_map={"": 0},
    ).eval()
    if args.adapter:
        from peft import PeftModel

        model = PeftModel.from_pretrained(model, args.adapter, local_files_only=True).eval()
    for key, tasks in cases.items():
        prompts = [render(tok, case) for case in tasks]
        variants = [("native", None)]
        if not args.extension:
            variants.append(("serial", EndAfterCall(tok)))
        for arm, processor in variants:
            torch.cuda.synchronize()
            started = time.perf_counter()
            rows = []
            for case, output in zip(tasks, generate(model, tok, prompts, processor=processor), strict=True):
                calls = decode(output["text"], case["function"][0])
                rows.append(dict(id=case["id"], calls=calls, **output))
            torch.cuda.synchronize()
            timing = dict(seconds=time.perf_counter() - started, batch=4,
                          inputs=sum(r["inputs"] for r in rows), outputs=sum(r["outputs"] for r in rows))
            (args.output / f"{key}-{arm}.timing").write_text(json.dumps(timing), "utf-8")
            (args.output / f"{key}-{arm}.json").write_text(json.dumps(rows, indent=2), "utf-8")
            print(key, arm, len(rows), sum(len(r["calls"]) for r in rows), flush=True)


if __name__ == "__main__":
    main()
