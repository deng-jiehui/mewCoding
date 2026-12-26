"""在文件写入后给出有界的语法和作用域提示，绝不导入或执行工作区代码。"""

from __future__ import annotations

import builtins
import re
import symtable
import sys
import warnings
from pathlib import Path

_MAX_CHARS = 96 * 1024
_BUILTINS = set(dir(builtins)) | {
    "__file__",
    "__cached__",
    "__path__",
    "__annotations__",
    "__builtins__",
    "__class__",
}
_DYNAMIC = re.compile(r"\bimport\s+\*|\b(?:exec|globals)\s*\(")


def _free_names(source: str) -> set[str]:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        table = symtable.symtable(source, "<workspace>", "exec")
    if _DYNAMIC.search(source):
        return set()
    defined = _BUILTINS.copy()
    used = set()
    stack = [table]
    while stack:
        scope = stack.pop()
        stack.extend(scope.get_children())
        for symbol in scope.get_symbols():
            if not symbol.is_global():
                continue
            if symbol.is_referenced():
                used.add(symbol.get_name())
            if symbol.is_assigned() or symbol.is_imported() or symbol.is_annotated():
                defined.add(symbol.get_name())
    return used - defined


def feedback(path: Path, text: str, before: bytes | None, inserted: str) -> str:
    if path.suffix != ".py" or len(text) > _MAX_CHARS:
        return ""
    try:
        try:
            names = _free_names(text)
        except SyntaxError as exc:
            ver = f"{sys.version_info.major}.{sys.version_info.minor}"
            return f"\n静态检查提示：当前 Python {ver} 在第 {exc.lineno or '?'} 行附近发现语法问题。请核对后再运行测试。"
        # 只报告当前编辑刚引入的标识符。不能通过编辑反馈读出文件中未展示的标识符。
        names.intersection_update(re.findall(r"\b\w{1,64}\b", inserted))
        if names and before and len(before) <= _MAX_CHARS:
            names.difference_update(_free_names(before.decode("utf-8")))
        if names:
            return (
                "\n静态检查提示：新增引用可能未定义（"
                + "、".join(sorted(names)[:4])
                + "）。核对参数、导入及调用方，其他函数的局部变量不会自动传入。"
            )
    except (
        SyntaxError,
        ValueError,
        RecursionError,
        OverflowError,
        MemoryError,
        SystemError,
    ):
        # 提示不能改变已成功提交的工具状态。
        return ""
    return ""


_FAILURES = (
    (
        re.compile(r"ValueError: (?:too many|not enough) values to unpack\b"),
        "序列解包数量不符。对照实际字段数，先区分输入类型或版本，再分别解包。核对入口和下游是否仍假设固定长度。",
    ),
    (
        re.compile(
            r"TypeError: .{1,180}(?:unexpected keyword argument|"
            r"required (?:positional|keyword-only) argument|positional arguments? but)"
        ),
        "调用参数和函数签名不一致。核对定义和所有调用方，并保留旧调用方式。",
    ),
    (
        re.compile(r"KeyError:"),
        "读取了缺失的键。检查产生数据的分支和可选字段，不要用默认值掩盖必填项错误。",
    ),
    (
        re.compile(r"IndexError:"),
        "访问越界。核对空输入、最后一个元素以及切片长度。",
    ),
    (
        re.compile(r"(?:NameError|UnboundLocalError):"),
        "名称在当前作用域中不可用。检查定义、导入及各条件分支是否都完成赋值。",
    ),
    (
        re.compile(r"(?:AttributeError|TypeError): .{0,180}NoneType"),
        "遇到空值。检查返回值、未命中及提前退出的分支。",
    ),
    (
        re.compile(r"(?:SyntaxError|IndentationError|TabError):"),
        "存在语法或缩进问题。重读报错行及前后文，先恢复可解析状态。",
    ),
)


def failure_hint(log: str) -> str:
    """支持文本与 JSON 中的异常行，仅返回最多两条固定建议，绝不转述日志内容。"""
    found = []
    lines = log[-16000:].replace("\\n", "\n").splitlines()
    for line in reversed(lines[-200:]):
        line = line.lstrip()
        for pattern, message in _FAILURES:
            if pattern.match(line) and message not in found:
                found.append(message)
                break
        if len(found) == 2:
            break
    return " ".join(found)
