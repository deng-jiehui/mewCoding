"""Single-call edit_file tasks. Only the verifier sees the expected file."""

from __future__ import annotations

import asyncio
import re
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from mewcode.tools.base import ToolContext
from mewcode.tools.file_tools import EditFileTool, ReadFileTool


@dataclass(frozen=True)
class EditTask:
    path: str
    instruction: str
    source: str
    expected: str

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-z][a-z0-9_]*\.py", self.path):
            raise ValueError("只允许单个 Python 文件名")
        if not self.source or self.source == self.expected:
            raise ValueError("任务必须包含待修改的文件和有效变更")

    def prompt(self, tokenizer) -> str:
        return edit_prompt(tokenizer, self.path, self.instruction, self.source)


def edit_prompt(tokenizer, path: str, instruction: str, source: str, *, bind_path=False) -> str:
    """Render a read-only problem without requiring a reference answer."""
    spec = EditFileTool().spec()
    parameters = deepcopy(spec.parameters)
    if bind_path:
        parameters["properties"]["path"]["enum"] = [path]
    messages = [
        {"role": "system", "content": "文件已经读过。请只调用一次 edit_file，不要解释，不要改变无关内容或格式。"},
        {"role": "user", "content": f"{instruction}\n已读取 {path}，原文如下：\n```python\n{source}```"},
    ]
    return tokenizer.apply_chat_template(
        messages, tokenize=False, add_generation_prompt=True, enable_thinking=False,
        tools=[{"type": "function", "function": {
            "name": spec.name, "description": spec.description, "parameters": parameters,
        }}],
    )


# Keep whitespace inside values, including indentation and any final newline.
_PARAMETER = re.compile(r"<parameter=(path|old_string|new_string)>\n(.*?)\n</parameter>", re.S)


def parse_edit(output: str) -> dict[str, str] | None:
    """Accept one native Qwen edit_file call, with no additional actions."""
    lines = output.strip().split("\n")
    if lines[:2] != ["<tool_call>", "<function=edit_file>"] or lines[-2:] != ["</function>", "</tool_call>"]:
        return None
    body = "\n".join(lines[2:-2])
    params = {}
    while body:
        match = _PARAMETER.match(body)
        if not match or match[1] in params or "<tool_call>" in match[2] or "<parameter=" in match[2]:
            return None
        params[match[1]] = match[2]
        body = body[match.end():].lstrip("\n")
    if params.keys() != {"path", "old_string", "new_string"} or not params["old_string"]:
        return None
    return params


async def _apply(task: EditTask, old_string: str, new_string: str) -> bool:
    with TemporaryDirectory(prefix="mew-edit-") as directory:
        ctx = ToolContext(Path(directory))
        target = ctx.cwd / task.path
        target.write_bytes(task.source.encode())
        result = await ReadFileTool().run(ctx, task.path)
        if result.is_error:
            raise RuntimeError(result.content)
        result = await EditFileTool().run(ctx, task.path, old_string, new_string)
        return not result.is_error and target.read_bytes() == task.expected.encode()


def verify(task: EditTask, output: str) -> bool:
    args = parse_edit(output)
    if not args or args["path"] != task.path:
        return False
    # Only the fixture determines the path. Never execute generated Python.
    return asyncio.run(_apply(task, args["old_string"], args["new_string"]))
