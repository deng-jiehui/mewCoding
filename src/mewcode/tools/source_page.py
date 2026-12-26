"""给大文件生成可连续翻页的行号视图，提纲只用于定位。"""

from __future__ import annotations

import re
from pathlib import Path

from mewcode.tools.registry import MAX_BYTES, MAX_LINES

DEFAULT_BYTES = 8192
_DEFAULT_LINES = 180
_INDEX_BYTES = 1400
DEFINITION = re.compile(
    r"^\s*(?:(?:async|export|declare|default|public|private|static|abstract|pub)\s+)*"
    r"(?:def|class|function|func|fn|interface|type|struct|enum|const|let|var)\s+(\w+)"
)


def _outline(lines: list[str], end: int) -> str:
    """优先列出后续顶层声明，最多扫描一万行，避免挤占正文。"""
    outer, nested = [], []
    for i in range(end, min(len(lines), end + 10_000)):
        line = lines[i]
        match = DEFINITION.match(line[:256])
        if not match or len(match[1]) > 80:
            continue
        group = nested if line[:1].isspace() else outer
        if len(group) < 40:
            group.append((i + 1, match[1]))
        if len(outer) == 40:
            break
    selected = []
    budget = _INDEX_BYTES
    for index, symbol in (outer + nested)[:40]:
        size = len(f"{index} {symbol}、".encode())
        if budget >= size:
            selected.append((index, symbol))
            budget -= size
    if not selected:
        return ""
    names = "、".join(f"{i} {s}" for i, s in sorted(selected))
    return "\n后续疑似声明，仅供定位，需用 offset 读取原文后才能按行编辑：" + names


def page(
    path: Path,
    lines: list[str],
    start: int,
    limit: int | None,
    *,
    compact: bool = False,
) -> tuple[str, int]:
    """返回显示内容和完整交付的行数。单行过长只能展示片段，不能据此编辑。"""
    size = DEFAULT_BYTES if limit is None else MAX_BYTES
    if compact and limit is not None and limit > 1:
        size = min(size, DEFAULT_BYTES * 2)
    requested = len(lines) if limit is None else min(len(lines), start + limit)
    stop = min(requested, start + (_DEFAULT_LINES if limit is None else MAX_LINES - 2))
    name = str(path)
    if len(name) > 512:
        name = "…" + name[-500:]
    heading = f"{name}（共 {len(lines)} 行，"
    space = size - len(heading.encode()) - 256
    rows = []
    for i in range(start, stop):
        row = f"{i + 1}│{lines[i]}"
        data = row.encode()
        if len(data) + 1 > space:
            if rows:
                break
            preview = data[:space].decode("utf-8", errors="ignore")
            note = "单行已截断，不能按行编辑"
            if (
                size < MAX_BYTES
                and len(data) + len(heading.encode()) + 257 <= MAX_BYTES
            ):
                note += f"，可用 offset={i + 1}, limit=1 读取整行"
            if i + 1 < len(lines):
                note += f"，下一行 offset={i + 2}"
            return f"{heading}第 {i + 1} 行节选）\n{preview}… [{note}]", 0
        rows.append(row)
        space -= len(data) + 1

    def build(index: str) -> str:
        last = start + len(rows)
        header = f"{heading}显示 {start + 1}-{last}）"
        result = "\n".join([header, *rows])
        if last < requested:
            extra = "增大 limit 不能扩展本页，" if compact and limit else ""
            result += (
                f"\n… [按完整行分页，输出已截断，{extra}继续读取 offset={last + 1}]"
            )
        return result + index

    # 有空间时附简要定位信息。小文件和显式范围读取不额外提供其他内容。
    if limit is None and not start and len(rows) < requested:
        outline = _outline(lines, len(rows))
        if outline:
            while len(rows) > 1 and space < len(outline.encode()):
                space += len(rows.pop().encode()) + 1
            if space >= len(outline.encode()):
                return build(outline), len(rows)
    return build(""), len(rows)
