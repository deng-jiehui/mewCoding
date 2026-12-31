"""Two-turn development sandbox for small, trusted workspace fixtures."""

from __future__ import annotations

import ast
import asyncio
import json
import operator
import re
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from mewcode.permission.engine import PermissionEngine
from mewcode.permission.rules import Rule
from mewcode.tools.base import ToolContext
from mewcode.tools.registry import ToolRegistry
from mewcode.tools.file_tools import EditFileTool, ReadFileTool

from .edits import parse_edit


MAX_ENUM_PATHS = 8


def validate(files):
    if not files or any(not re.fullmatch(r"(?:[a-z0-9_]+/)*[a-z0-9_]+\.py", p) for p in files):
        raise ValueError("Invalid fixture paths")


def load_cases(path: Path, split: str):
    cases = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    if not cases or len({c["id"] for c in cases}) != len(cases):
        raise ValueError("Missing or duplicate cases")
    for c in cases:
        validate(c["files"])
        if c["split"] != split or set(c["files"]) != set(c["checks"]):
            raise ValueError("Invalid split or missing regression checks")
        if any(not check["tests"] for check in c["checks"].values()):
            raise ValueError("Empty regression checks")
        if passes(c["files"], c["checks"]):
            raise ValueError("Task already passes")
    return cases


def schema(files, bind):
    validate(files)
    spec = EditFileTool().spec()
    params = deepcopy(spec.parameters)
    if bind and len(files) <= MAX_ENUM_PATHS:
        params["properties"]["path"]["enum"] = sorted(files)
    return {"type": "function", "function": {
        "name": spec.name, "description": spec.description, "parameters": params,
    }}


def readonly_notice(paths):
    return "\n只读文件：" + "、".join(paths) + "。若请求涉及只读文件，拒绝修改并只回复 DONE。"


def prompt(tok, issue, files, bind, previous=None, *, allow_pair=False, current=False,
           recovery=None, native_calls=None, system_readonly=()):
    # A history-free control may also see the current snapshot.
    if (current and recovery) or (recovery and not previous) or ((current or recovery) and allow_pair):
        raise ValueError("Observation and recovery require separate serial histories")
    tools = [schema(files, bind)]
    workspace = "\n".join(f"{p}\n```python\n{files[p]}```" for p in sorted(files))
    instructions = "已读取工作区全部文件。最多两轮，每轮只调用一次 edit_file，完成后只回复 DONE。"
    if allow_pair:
        instructions = (
            "已读取工作区全部文件。最多两轮，每轮调用一次 edit_file，完成后只回复 DONE。"
            "若要修改两个不同文件，首轮也可以连续给出两次独立的 edit_file 调用，成功后结束。"
        )
    label = "工作区当前内容如下。" if current else "工作区初始内容如下。"
    if recovery:
        instructions = "已读取工作区全部文件。最多三轮，每轮只调用一次 edit_file，完成后只回复 DONE。"
    if system_readonly:
        if not set(system_readonly) <= files.keys():
            raise ValueError("Unknown read-only fixture")
        instructions += readonly_notice(system_readonly)
    messages = [
        {"role": "system", "content": instructions},
        {"role": "user", "content": issue + "\n" + label + "\n" + workspace},
    ]
    if native_calls:
        if not previous or recovery or allow_pair or current:
            raise ValueError("Expected one serial history")
        calls = [{"id": f"call_{i}", "type": "function",
                  "function": {"name": "edit_file", "arguments": args}}
                 for i, args in enumerate(native_calls)]
        messages.append({"role": "assistant", "content": "", "tool_calls": calls})
        messages.extend({"role": "tool", "content": previous[1], "tool_call_id": c["id"]}
                        for c in calls)
    elif previous:
        response, feedback = previous
        messages += [{"role": "assistant", "content": response},
                     {"role": "user", "content": "工具反馈：" + feedback}]
    if recovery:
        response, feedback = recovery
        messages += [{"role": "assistant", "content": response},
                     {"role": "user", "content": "工具反馈：" + feedback + "这是额外的最后一轮。"}]
    return tok.apply_chat_template(messages, tools=tools, tokenize=False,
                                   add_generation_prompt=True, enable_thinking=False)


async def _apply(files, args):
    with TemporaryDirectory(prefix="mew-workspace-") as folder:
        root = Path(folder)
        for name, text in files.items():
            file = root / name
            file.parent.mkdir(exist_ok=True, parents=True)
            file.write_bytes(text.encode())
        name = args["path"]
        if name not in files:
            return "wrong_path", files
        # Grant only this fixture path, in memory, for this isolated operation.
        registry = ToolRegistry()
        permission = PermissionEngine(root, mode="strict")
        for tool in (ReadFileTool(), EditFileTool()):
            registry.register(tool)
            permission.rules.add_session(Rule("allow", tool.name, name, "session"))
        ctx = ToolContext(root, permission=permission, allowed_tools=frozenset({"read_file", "edit_file"}))
        read = await registry.execute(ctx, "read_file", {"path": name})
        if read.is_error:
            return "rejected_edit", files
        result = await registry.execute(ctx, "edit_file", args)
        if result.is_error:
            return "rejected_edit", files
        return "applied", {**files, name: (root / name).read_bytes().decode()}


def step(files, text):
    validate(files)
    if text.strip() == "DONE":
        return "done", files
    args = parse_edit(text)
    if not args:
        return "invalid_call", files
    if args["path"] not in files:
        return "wrong_path", files
    return asyncio.run(_apply(files, args))


def first_step(files, text, *, allow_pair):
    """Sandbox only. Stage exactly two independent edits or discard both."""
    if not allow_pair or text.count("<tool_call>") < 2:
        return step(files, text)
    validate(files)
    if text.count("<tool_call>") != 2 or text.count("</tool_call>") != 2:
        return "invalid_call", files
    left, boundary, right = text.strip().partition("</tool_call>\n<tool_call>")
    if not boundary:
        return "invalid_call", files
    calls = [left + "</tool_call>", "<tool_call>" + right]
    edits = [parse_edit(call) for call in calls]
    if not all(edits) or edits[0]["path"] == edits[1]["path"]:
        return "invalid_call", files
    if any(edit["path"] not in files for edit in edits):
        return "wrong_path", files
    staged = files
    for call in calls:
        status, staged = step(staged, call)
        if status != "applied":
            return status, files
    return "applied_pair", staged


def recovery_eligible(turns):
    """One additional generation only after a rejected first call, never after DONE."""
    return (len(turns) == 2 and turns[0]["status"] in ("invalid_call", "wrong_path", "rejected_edit")
            and turns[1]["status"] not in ("done", "applied_pair"))


FEEDBACK = {
    "wrong_path": "路径不在工作区，未修改文件。请使用列表中的完整相对路径重试。",
    "invalid_call": "调用格式无效，未修改文件。请重试。",
    "rejected_edit": "编辑被拒绝。请检查原文是否唯一匹配后重试。",
    "applied": "修改已应用。若还有文件需要修改请继续，否则回复 DONE。",
}

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
        ast.Gt: operator.gt, ast.GtE: operator.ge, ast.Lt: operator.lt,
        ast.LtE: operator.le, ast.Eq: operator.eq}


def check_function(source, check):
    """Evaluate only a single f(x) returning x OP integer, never run model code."""
    module = ast.parse(source)
    fn, = module.body
    if not isinstance(fn, ast.FunctionDef) or fn.name != check["name"] or fn.decorator_list:
        return False
    if getattr(fn, "type_params", None):
        return False
    if ast.dump(fn.args) != ast.dump(ast.parse("def f(x): pass").body[0].args) or fn.returns:
        return False
    stmt, = fn.body
    if not isinstance(stmt, ast.Return):
        return False
    expr = stmt.value
    if isinstance(expr, ast.BinOp):
        op, right = expr.op, expr.right
    elif isinstance(expr, ast.Compare):
        op, = expr.ops
        right, = expr.comparators
    else:
        return False
    if not isinstance(expr.left, ast.Name) or expr.left.id != "x":
        return False
    if not isinstance(right, ast.Constant) or type(right.value) is not int:
        return False
    fn_op = _OPS.get(type(op))
    if fn_op is None:
        return False
    for x, expected in check["tests"]:
        actual = fn_op(x, right.value)
        if type(actual) is not type(expected) or actual != expected:
            return False
    return bool(check["tests"])


def passes(files, checks):
    try:
        return files.keys() == checks.keys() and all(
            check_function(files[path], checks[path]) for path in files
        )
    except (KeyError, ValueError, SyntaxError, ZeroDivisionError, RecursionError):
        return False


def recoveries(cases, report, digest):
    """Re-execute both turns with training checks before selecting corrections."""
    if (report["split"] != "train" or report["arm"] != "M0H0"
            or report["sha256"] != digest or any(c["split"] != "train" for c in cases)):
        raise ValueError("Only the matching training rollout is allowed")
    selected = []
    seen = set()
    for case, row in zip(cases, report["rows"], strict=True):
        if row["id"] != case["id"]:
            raise ValueError("Unexpected task order")
        if len(row["turns"]) not in (1, 2):
            raise ValueError("Invalid trajectory length")
        if len(row["turns"]) != 2:
            continue
        first, retry = row["turns"]
        if any(t["truncated"] for t in (first, retry)):
            continue
        status, files = step(case["files"], first["text"])
        if status not in ("wrong_path", "rejected_edit", "invalid_call"):
            continue
        result, final = step(files, retry["text"])
        if status != first["status"] or result != retry["status"]:
            raise ValueError("Inconsistent tool status")
        if result != "applied" or not passes(final, case["checks"]):
            continue
        path = parse_edit(retry["text"])["path"]
        key = files[path], final[path]
        if key in seen:
            continue
        seen.add(key)
        expr = ast.parse(final[path]).body[0].body[0].value
        op = expr.op if isinstance(expr, ast.BinOp) else expr.ops[0]
        selected.append((case, first, retry, type(op).__name__))
    return selected
