"""为完整可见的短 Python 模块提供确定的替换范围，不自行读取文件。"""

from __future__ import annotations

import ast
import re
import warnings
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from mewcode.providers.base import ToolCallDone, ToolSpec

if TYPE_CHECKING:
    from mewcode.tools.base import ToolContext

Definition = tuple[str, int, int]
_IDENTIFIER = re.compile(r"[A-Za-z_]\w{0,63}", re.ASCII)
_PATH = re.compile(r"[\w./-]{1,120}", re.ASCII)
_PUNCTUATION = re.compile(r"[+\-*/~^@&|%<>()[\]{}:]")


def definitions(data: bytes) -> tuple[Definition, ...]:
    """仅从已完整显示的小文件提取顶层定义，不导入代码或保存源码。"""
    if len(data) > 8192 or len(data.splitlines()) > 60:
        return ()
    try:
        source = data.decode("utf-8")
        # ast 行号只认常规换行，必须与 read_file 的行号相符。
        if re.search(r"[\v\f\x1c-\x1e\x85\u2028\u2029]", source):
            return ()
        if len(_PUNCTUATION.findall(source)) > 512:
            return ()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, OverflowError, MemoryError):
        return ()
    found = []
    seen = set()
    has_function = False
    previous = 0
    for node in tree.body:
        first = node.lineno
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.decorator_list
        ):
            first = node.decorator_list[0].lineno
        # 同一整行不能包含相邻语句，装饰器同属函数。
        if not node.end_lineno or first <= previous:
            return ()
        previous = node.end_lineno
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            name = node.name
            has_function = True
        elif (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            name = node.targets[0].id
        else:
            return ()
        if not _IDENTIFIER.fullmatch(name) or name in seen:
            return ()
        seen.add(name)
        found.append((name, first, node.end_lineno))
    if not has_function or len(found) > 12:
        return ()
    return tuple(found)


def visible_functions(data: bytes, first: int, last: int) -> tuple[Definition, ...]:
    """行号编辑的补充提示。只保留完整可见的函数名及行号，绝不扩大读取范围。"""
    if len(data) > 96 * 1024 or last < first:
        return ()
    try:
        source = data.decode("utf-8")
        if re.search(r"[\v\f\x1c-\x1e\x85\u2028\u2029]", source):
            return ()
        if len(_PUNCTUATION.findall(source)) > 8192:
            return ()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, OverflowError, MemoryError):
        return ()
    items = []
    for block in tree.body:
        for node in block.body if isinstance(block, ast.ClassDef) else (block,):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            start = (
                node.decorator_list[0].lineno if node.decorator_list else node.lineno
            )
            if (
                node.end_lineno
                and first <= start <= node.end_lineno <= last
                and _IDENTIFIER.fullmatch(node.name)
            ):
                items.append((node.name, start, node.end_lineno))
                if len(items) == 12:
                    return tuple(items)
    return tuple(items)


def function_hint(ctx: ToolContext) -> str:
    """只提示最近显示的文件。多文件时明确相对路径，避免行号被当作另一文件的。"""
    turn = ctx.turn.id if ctx.turn else ""
    if not ctx.read_spans:
        return ""
    path, span = next(reversed(ctx.read_spans.items()))
    if span.turn_id != turn or not span.functions:
        return ""
    prefix = ""
    if len(ctx.read_spans) > 1:
        try:
            prefix = path.relative_to(ctx.cwd).as_posix()
        except ValueError:
            return ""
        if not _PATH.fullmatch(prefix) or any(
            part.startswith(".") for part in prefix.split("/")
        ):
            return ""
        prefix += " "
    labels = []
    for name, first, last in span.functions:
        if sum(map(len, labels)) + len(name) > 280:
            break
        labels.append(f"{name} {first}-{last}")
    if not labels:
        return ""
    return (
        prefix
        + "当前完整可见的函数范围（含装饰器）："
        + "，".join(labels)
        + "。避免误删相邻定义。"
    )


def _preview(source: str) -> bool:
    if len(source) > 96 * 1024 or len(_PUNCTUATION.findall(source)) > 8192:
        return False
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            ast.parse(source)
    except (ValueError, RecursionError, OverflowError, MemoryError):
        return False
    return True


def guard_python(source: str, *, original: bytes | None = None) -> None:
    """仅拦截已知可解析版本引入的明确语法错误。按定义替换时旧版已由读取阶段验证。"""
    try:
        _preview(source)
        return
    except SyntaxError as error:
        location = f"第 {error.lineno or 1} 行"
        if error.offset and error.offset > 0:
            location += f"第 {error.offset} 列"
        kind = "缩进" if isinstance(error, IndentationError) else "语法"
        detail = "检查函数头末尾的冒号、换行和函数体缩进，括号应成对闭合。"
        # 解析器的原始报错可能包含源码或标识符，只返回固定类别和数字。
        if "forgot a comma" in error.msg:
            detail = "可能漏了逗号。核对相邻两项的分隔符，尤其是替换行的末尾。"
        for opener, name in [("(", "圆括号"), ("[", "方括号"), ("{", "花括号")]:
            if error.msg == f"'{opener}' was never closed":
                detail = f"该处左{name}未闭合。核对后续行对应的右{name}，可把复杂表达式拆成局部变量。"
                break
    if original is None:
        label = "定义"
        hint = "原定义未变，可重选同一 target。"
    else:
        try:
            if len(original) > 96 * 1024 or not _preview(original.decode("utf-8")):
                return
        except (SyntaxError, UnicodeDecodeError):
            return
        label = "文件"
        hint = "原文件未变。先修正上述问题，或按已读取的范围局部修改。"
    raise ValueError(
        f"{label}预检未写入，当前 Python 在替换后{location}发现{kind}问题。"
        f"{detail}{hint}"
    )


@dataclass(frozen=True)
class DefinitionEdit(ToolSpec):
    """选择只负责还原参数。权限、钩子、版本、行号和快照仍由原流程处理。"""

    ranges: dict[str, tuple[str, int, int]] = field(repr=False)

    def expand(self, call: ToolCallDone) -> ToolCallDone:
        args = call.input
        if call.name != self.name or not isinstance(args, dict) or "target" not in args:
            return call
        label = args["target"]
        if (
            not isinstance(label, str)
            or label not in self.ranges
            or set(args) != {"target", "new_string"}
        ):
            # 不在无效标签和另行提供的路径中猜选，保留参数校验失败。
            return replace(call, input={"target": label})
        path, first, last = self.ranges[label]
        return replace(
            call,
            input={
                "path": path,
                "start_line": first,
                "end_line": last,
                "new_string": args["new_string"],
            },
        )


def definition_edit(ctx: ToolContext) -> DefinitionEdit | None:
    if not ctx.turn or not 1 <= len(ctx.read_spans) <= 4:
        return None
    ranges = {}
    for file, span in ctx.read_spans.items():
        if span.turn_id != ctx.turn.id or not span.definitions:
            return None
        try:
            path = file.relative_to(ctx.cwd).as_posix()
        except ValueError:
            return None
        if not _PATH.fullmatch(path) or ".." in path.split("/"):
            return None
        for name, first, last in span.definitions:
            if not span.first <= first <= last <= span.last:
                return None
            ranges[f"{path}::{name} [{first}-{last}]"] = (path, first, last)
    if not ranges or len(ranges) > 12 or sum(map(len, ranges)) > 800:
        return None
    return DefinitionEdit(
        "edit_file",
        "在已读文件中选择一个函数或变量定义，完整替换该定义（含装饰器），保留其余行。"
        "不要复制原文件的导入或行号。修改多个文件可分别调用，重复修改同一文件须重读。",
        {
            "type": "object",
            "properties": {
                "target": {"type": "string", "enum": list(ranges)},
                "new_string": {"type": "string", "description": "完整的新定义及函数体"},
            },
            "required": ["target", "new_string"],
            "additionalProperties": False,
        },
        ranges,
    )
