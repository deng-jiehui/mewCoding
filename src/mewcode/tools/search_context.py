"""从本次搜索已获准的文本中补充 Python 外围定义位置。只做静态导航。"""

from __future__ import annotations

import ast
import warnings
from bisect import bisect_left, bisect_right
from collections import Counter

from mewcode.evolution.preferences import private


def _safe(name: str) -> bool:
    return len(name) <= 72 and name.isidentifier() and not private(name)


def _locations(source: str, rows: dict[int, str]) -> dict[str, str]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, OverflowError, MemoryError):
        return {}
    classes = [node for node in tree.body if isinstance(node, ast.ClassDef)]
    counts = Counter(c.name for c in classes)
    known = {}
    result = {}
    numbers = sorted(rows)
    for node in classes:
        if counts[node.name] != 1 or not _safe(node.name):
            continue
        # 名称相同的静态引用仅提供跳转位置，不能据此推断运行时继承关系。
        bases = [
            known[base.id]
            for base in node.bases
            if isinstance(base, ast.Name) and base.id in known
        ]
        key = f"{node.name}@{node.lineno}"
        known[node.name] = key
        start = bisect_left(numbers, node.lineno)
        stop = bisect_right(numbers, node.end_lineno or node.lineno)
        if start == stop:
            continue
        suffix = " 同文件基类名 " + "、".join(bases[:2]) if bases else ""
        if node.lineno in rows and suffix:
            result[rows[node.lineno]] = key + suffix
        for method in node.body:
            if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not _safe(method.name):
                continue
            first = bisect_left(numbers, method.lineno, start, stop)
            end = bisect_right(numbers, method.end_lineno or method.lineno, first, stop)
            label = f"{node.name}.{method.name}@{method.lineno}" + suffix
            for n in numbers[first:end]:
                result[rows[n]] = label
    return result


class Locations:
    """不打开其他文件，不接触读写凭证，只注解当前页的原始结果。"""

    def __init__(self):
        self._labels: dict[str, str] = {}
        self._files = 4
        self._remaining = 1024 * 1024

    def collect(self, path, source, rows):
        if (
            not rows
            or not self._files
            or path.suffix != ".py"
            or len(source) > self._remaining
            or "class " not in source
            or source.count("\n") > 20000
        ):
            return
        self._files -= 1
        self._remaining -= len(source)
        # 搜索使用 splitlines。若物理行和搜索行存在不同的分隔符，不给出推测位置。
        if len(source.splitlines()) != source.count("\n") + int(
            not source.endswith("\n")
        ):
            return
        self._labels.update(_locations(source, rows))

    def annotate(self, lines: list[str], size: int) -> str:
        prefix = "… [外围定义仅供定位，@ 后为起始行号，需用 read_file 查证。"
        budget = min(1200, size) - len(prefix.encode()) - 8
        parts = []
        seen = set()
        for index, line in enumerate(lines, 1):
            label = self._labels.get(line)
            if not label or label in seen:
                continue
            text = f"第{index}条 {label}"
            budget -= len(text.encode()) + 3
            if budget < 0:
                break
            parts.append(text)
            seen.add(label)
            if len(parts) == 16:
                break
        return prefix + "，".join(parts) + "]" if parts else ""
