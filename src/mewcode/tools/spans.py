"""整行修改需要同一轮直接读取的文件版本，原文修改仍只接受唯一精确匹配。"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field

from mewcode.tools.definitions import Definition


def lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def newline(text: str) -> str:
    match = re.search(r"\r\n?|\n", text)
    return match[0] if match else os.linesep


def _offset(text: str, index: int) -> int:
    # 还原 LF 视图中的字符偏移，不改动编辑范围以外的混合换行。
    for match in re.finditer("\r\n", text):
        if match.start() >= index:
            break
        index += 1
    return index


def edit_exact(text: str, old: str, new: str) -> str:
    source = lf(text)
    needle = lf(old)
    if not needle:
        raise ValueError("old_string 不能为空")
    count = source.count(needle)
    if count == 0:
        raise ValueError("未找到原文：old_string 与当前文件不匹配。")
    if count != 1:
        raise ValueError(f"old_string 匹配 {count} 处，请增加上下文使其唯一。")
    start = source.index(needle)
    if source.find(needle, start + 1) >= 0:
        raise ValueError("old_string 有重叠匹配，请增加上下文使其唯一。")
    left, right = _offset(text, start), _offset(text, start + len(needle))
    return text[:left] + lf(new).replace("\n", newline(text)) + text[right:]


@dataclass(frozen=True)
class ReadSpan:
    turn_id: str
    fingerprint: bytes
    first: int
    last: int
    definitions: tuple[Definition, ...] = field(default=(), repr=False)
    functions: tuple[Definition, ...] = field(default=(), repr=False)

    @classmethod
    def record(
        cls,
        turn_id: str,
        content: bytes,
        first: int,
        last: int,
        *,
        definitions=(),
        functions=(),
    ):
        return cls(
            turn_id,
            hashlib.sha256(content).digest(),
            first,
            last,
            definitions,
            functions,
        )

    def replace(self, turn_id: str, data: bytes, start: int, end: int, new: str) -> str:
        if self.turn_id != turn_id:
            raise ValueError("行号超出本轮最近一次读取范围，请用 read_file 重新读取。")
        if hashlib.sha256(data).digest() != self.fingerprint:
            raise ValueError("文件已变化，拒绝覆盖。请重新读取并确认行号。")
        if not self.first <= start <= end <= self.last:
            raise ValueError(
                f"行号超出本轮最近一次读取范围 {self.first}-{self.last}。"
                "首末行均为原文件行号，不是新内容的行数。必要时用 read_file 重读。"
            )
        text = data.decode("utf-8")
        lines = text.splitlines(keepends=True)
        original = "".join(lines[start - 1 : end])
        eol = (
            newline(original) if "\n" in original or "\r" in original else newline(text)
        )
        replacement = lf(new).replace("\n", eol)
        if (
            replacement
            and not replacement.endswith(("\r", "\n"))
            and original.endswith(("\r", "\n"))
        ):
            replacement += eol
        lines[start - 1 : end] = [replacement]
        return "".join(lines)
