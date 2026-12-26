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
