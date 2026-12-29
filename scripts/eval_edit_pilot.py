"""Generate, but never execute, localized SWE-bench Lite dev repair candidates."""

import argparse
import ast
import asyncio
import difflib
import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from mewcode.tools.base import ToolContext
from mewcode.tools.file_tools import EditFileTool, ReadFileTool
from mewcode.training.edits import edit_prompt, parse_edit
from mewcode.training.grpo import decode_call


@dataclass(frozen=True)
class Case:
    instance: str
    commit: str
    path: str
    line: int


# Locations come from the public issue text. No gold diffs or test results.
CASES = (
    Case("marshmallow-code__marshmallow-1359", "b40a0f4e33823e6d0f341f7e8684e359a99060d1",
         "src/marshmallow/fields.py", 1117),
    Case("pydicom__pydicom-1256", "49a3da4a3d9c24d7e8427a25048a1c7d5c4f7724",
         "pydicom/jsonrep.py", 227),
)
# A second development pair. For the iterable issue we prelocate the string
# representation method of the named class. The other location is in the trace.
FOCUS_CASES = (
    Case("pydicom__pydicom-1139", "b9fb05c177b685bf683f7f57b2d57374eb7d882d",
         "pydicom/valuerep.py", 750),
    Case("pydicom__pydicom-1694", "f8cf45b6c121e5a4bf4a43f71aba3bc64af3db9c",
         "pydicom/dataset.py", 2495),
)
# Unseen repositories. Locations come from the public term3 expression and stack.
TRANSFER_CASES = (
    Case("pvlib__pvlib-python-1154", "0b8f24c265d76320067a5ee908a57d475cd1bb24",
         "pvlib/irradiance.py", 889),
    Case("pylint-dev__astroid-1268", "ce5cbce5ba11cdc2f8139ade66feea1e181a7944",
         "astroid/nodes/as_string.py", 56),
)
DEV_SHA = "b90bcbfaca1b5f65155500124a977876c264a4003ab384aca4dfc39a54bef89f"
CHECK = "先核对目标对象和参数，保留无关分支。选择能唯一定位的最小原文片段，直接调用工具，不输出代码块。"


def problems(root: Path, cases=CASES):
    data = root / "dev.parquet"
    if hashlib.sha256(data.read_bytes()).hexdigest() != DEV_SHA:
        raise ValueError("Unexpected dev split")
    import pyarrow.parquet as pq

    columns = ["instance_id", "base_commit", "repo", "problem_statement"]
    rows = {r["instance_id"]: r for r in pq.read_table(data, columns=columns).to_pylist()}
    for case in cases:
        row = rows[case.instance]
        if row["base_commit"] != case.commit:
            raise ValueError(case.instance)
        directory = row["repo"].split("/")[-1] + "-" + case.commit
        yield case, row["problem_statement"], (root / directory / case.path).read_text("utf-8")


def focused_source(source: str, line: int) -> str:
    """Keep whole methods around the public location, preserving indentation."""
    lines = source.splitlines(keepends=True)
    tree = ast.parse(source)
    classes = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)
               and n.lineno <= line <= n.end_lineno]
    parent = min(classes, key=lambda n: n.end_lineno - n.lineno) if classes else tree
    selected = [n for n in parent.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and n.lineno <= line + 12 and n.end_lineno >= line - 12]
    if not selected:
        return "".join(lines[max(0, line - 31):line + 30])
    start = min([selected[0].lineno] + [d.lineno for d in selected[0].decorator_list])
    header = lines[parent.lineno - 1] if classes else ""
    return header + "".join(lines[start - 1:selected[-1].end_lineno])


def render(tokenizer, case, issue, source, harness):
    window = "".join(source.splitlines(keepends=True)[max(0, case.line - 181):case.line + 60])
    instruction = "修复以下问题，所示文件为相关片段。\n" + issue
    if harness in ("H2", "H2P"):
        window = focused_source(source, case.line)
    if harness == "H1":
        instruction += "\n" + CHECK
    return edit_prompt(tokenizer, Path(case.path).name, instruction, window,
                       bind_path=harness in ("H3", "H2P"))


async def candidate(path: str, source: str, text: str) -> tuple[str, str]:
    args = parse_edit(text)
    name = Path(path).name
    if args is None or args["path"] != name:
        return "invalid_call", ""
    with TemporaryDirectory() as tmp:
        ctx = ToolContext(Path(tmp))
        target = ctx.cwd / name
        target.write_text(source, encoding="utf-8")
        read = await ReadFileTool().run(ctx, name)
        if read.is_error:
            raise RuntimeError(read.content)
        result = await EditFileTool().run(ctx, name, args["old_string"], args["new_string"])
        if result.is_error:
            return "rejected_edit", ""
        changed = target.read_text("utf-8")
    diff = difflib.unified_diff(
        source.splitlines(keepends=True), changed.splitlines(keepends=True),
        fromfile="a/" + path, tofile="b/" + path,
    )
    return "candidate", "".join(diff)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("root", "model", "adapter", "output"):
        parser.add_argument("--" + option, type=Path, required=True)
    parser.add_argument("--pilot", choices=("original", "focus", "path", "transfer"), default="original")
    parser.add_argument("--control", type=Path)
    args = parser.parse_args()
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["USE_HUB_KERNELS"] = "0"
    import torch
    from peft import PeftModel
    from transformers import AutoTokenizer, Qwen3_5ForCausalLM, set_seed

    selection = {"original": CASES, "transfer": TRANSFER_CASES}.get(args.pilot, FOCUS_CASES)
    variants = {"original": ("H0", "H1"), "focus": ("H0", "H2"),
                "path": ("H0", "H3", "H2", "H2P"), "transfer": ("H0", "H3")}[args.pilot]
    cases = list(problems(args.root, selection))
    args.output.mkdir(parents=True, exist_ok=False)
    set_seed(42)
    tok = AutoTokenizer.from_pretrained(args.model, local_files_only=True)
    model = Qwen3_5ForCausalLM.from_pretrained(
        args.model, local_files_only=True, dtype=torch.bfloat16, device_map={"": 0},
    ).eval()
    models = ["M0", "M1"] + (["MC"] if args.control else [])
    for arm in [m + h for m in models for h in variants]:
        if arm == "M1H0":
            model = PeftModel.from_pretrained(model, args.adapter, local_files_only=True).eval()
        if arm == "MCH0":
            model.load_adapter(args.control, adapter_name="control", local_files_only=True)
            model.set_adapter("control")
            model.eval()
        folder = args.output / arm
        folder.mkdir()
        for case, issue, source in cases:
            prompt = render(tok, case, issue, source, arm[2:])
            inputs = tok(prompt, return_tensors="pt").to(model.device)
            size = inputs.input_ids.shape[1]
            if size > 8192:
                raise ValueError("Context budget exceeded")
            with torch.inference_mode():
                tokens = model.generate(
                    **inputs, do_sample=False, max_new_tokens=384,
                    pad_token_id=tok.pad_token_id, eos_token_id=tok.eos_token_id,
                )[0, size:].tolist()
            text = decode_call(tok, tokens)
            status, patch = asyncio.run(candidate(case.path, source, text))
            if not text:
                status = "empty_or_truncated"
            record = dict(arm=arm, instance=case.instance, status=status, output=text,
                          prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
                          source_sha256=hashlib.sha256(source.encode()).hexdigest(),
                          input_tokens=size, output_tokens=len(tokens))
            (folder / (case.instance + ".diff")).write_text(patch, encoding="utf-8")
            (folder / (case.instance + ".json")).write_text(
                json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8",
            )
            print(arm, case.instance, status, size, len(tokens), flush=True)


if __name__ == "__main__":
    main()
