"""按逻辑行检查局部替换对类边界的影响，不解析或执行整个大型模块的语法树。"""

from __future__ import annotations

import builtins
import io
import re
import tokenize
from dataclasses import dataclass, field

_MAX_SOURCE = 768 * 1024


@dataclass
class _Outline:
    classes: dict[int, str] = field(default_factory=dict)
    stops: dict[int, int] = field(default_factory=dict)
    methods: dict[int, int] = field(default_factory=dict)
    plain: dict[int, str] = field(default_factory=dict)
    tails: dict[int, int] = field(default_factory=dict)
    bases: dict[int, str] = field(default_factory=dict)
    first_use: dict[str, int] = field(default_factory=dict)


def _outline(text: str) -> _Outline:
    result = _Outline()
    owner = depth = method = 0
    decorator = False
    head = []
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        kind = token.type
        if kind == tokenize.INDENT:
            depth += 1
        elif kind == tokenize.DEDENT:
            depth -= 1
            if not depth and owner:
                result.stops[owner] = token.start[0]
        elif kind == tokenize.ERRORTOKEN:
            raise ValueError("无法识别词法边界")
        elif kind == tokenize.NEWLINE:
            if method and depth >= 2:
                result.tails[method] = token.start[0]
            if head:
                method = 0
                line = head[0].start[0]
                words = [item.string for item in head]
                if depth == 0:
                    owner = 0
                    if words[0] == "class" and len(words) >= 3:
                        owner = line
                        result.classes[line] = words[1]
                        if (
                            len(words) >= 6
                            and words[2] == "("
                            and words[4:6] == [")", ":"]
                        ):
                            result.bases[line] = words[3]
                elif (
                    depth == 1
                    and owner
                    and (words[0] == "def" or words[:2] == ["async", "def"])
                ):
                    result.methods[line] = owner
                    method = line
                    pos = 1 if words[0] == "def" else 2
                    if (
                        not decorator
                        and len(head) > pos
                        and head[pos].type == tokenize.NAME
                    ):
                        result.plain[line] = words[pos]
                decorator = depth == 1 and words[0] == "@"
            head.clear()
        elif kind not in {tokenize.NL, tokenize.COMMENT, tokenize.ENDMARKER}:
            if kind == tokenize.NAME:
                result.first_use.setdefault(token.string, token.start[0])
            if depth < 2 and len(head) < 6:
                head.append(token)
    return result


def _guard_duplicate(old: _Outline, new: _Outline, first: int, last: int, end: int):
    # 只处理原方法内部发生的插入。装饰器、重载、完整替换和有意新增方法不在此推断。
    owner = next(
        (
            old.methods[line]
            for line, tail in old.tails.items()
            if line < first and tail > last
        ),
        None,
    )
    if owner is None:
        return
    previous = {name for line, name in old.plain.items() if old.methods[line] == owner}
    for line, name in new.plain.items():
        if (
            first <= line <= end
            and new.methods[line] == owner
            and name in previous
            and new.tails.get(line, 0) > end
        ):
            raise ValueError(
                "文件预检未写入。改动在另一方法中途插入了同名方法，"
                "会接收后面未改的语句。请用 search_code 查找原声明，"
                "再用 read_file 核对所在类及行号，替换目标方法本身。"
            )


def _lost_sibling(
    old: _Outline, new: _Outline, first: int, last: int, end: int, source: str
) -> bool:
    # 替换一直跨进目标方法中途，保留它的末尾，却把前面的完整方法抹掉了。
    target = next(
        (line for line in old.plain if first <= line <= last < old.tails.get(line, 0)),
        None,
    )
    if target is None:
        return False
    owner = old.methods[target]
    gone = {
        name
        for line, name in old.plain.items()
        if old.methods[line] == owner
        and first <= line <= old.tails.get(line, 0) <= last
    }
    if (
        not gone
        or owner >= first
        or not any(
            name == old.plain[target]
            and new.methods[line] == owner
            and first <= line <= end < new.tails.get(line, 0)
            for line, name in new.plain.items()
        )
    ):
        return False

    # 仅对疑似跨界的替换再核对一次词法单元，跳过注释、字面量及不明确的绑定。
    callers = {
        line: tail
        for line, tail in new.tails.items()
        if new.methods[line] == owner
        and line in new.plain
        and (tail < first or line > end)
    }
    stop = new.stops.get(owner)
    if not callers or not stop:
        return False
    called = set()
    recent = []
    until = 0
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type in {tokenize.NL, tokenize.COMMENT}:
            continue
        line = token.start[0]
        if line < owner:
            continue
        if line >= stop:
            break
        until = callers.get(line, until)
        word = token.string
        if word in gone and recent[-1:] != ["."]:
            gone.discard(word)
        if recent and recent[-1] in gone:
            if word in {"=", ":"}:
                gone.discard(recent[-1])
            elif (
                word == "("
                and line <= until
                and recent[-3:-1] == ["self", "."]
                and recent[-4:-3] != ["."]
            ):
                called.add(recent[-1])
        recent = [*recent[-3:], word]
    return bool(gone & called)


def guard_classes(original: bytes, source: str, first: int, last: int) -> None:
    if max(len(source), len(original)) > _MAX_SOURCE:
        return
    # 只扫描可能插入顶层类或方法的局部替换。跳过异常编码和不明确的动态绑定。
    if "class " not in source and "class\t" not in source:
        return
    try:
        before = original.decode("utf-8")
        if re.search(r"[\v\f\x1c-\x1e\x85\u2028\u2029]", before + source):
            return
        old_lines, new_lines = before.splitlines(), source.splitlines()
        shift = len(new_lines) - len(old_lines)
        end = last + shift
        added = new_lines[first - 1 : end]
        changes_class = any(line.startswith(("class ", "class\t")) for line in added)
        changes_method = any(
            re.match(r"^[ \t]+(?:async\s+)?def\s+", line) for line in added
        )
        if not changes_method and not (
            changes_class
            and any(
                re.match(r"^(?:[ \t]+(?:async\s+)?def|class)\s+", line)
                for line in old_lines[first - 1 : last]
            )
        ):
            return
        if re.search(r"\bimport\s+\*|\b(?:exec|globals)\s*\(", before + source):
            return
        if max(map(len, old_lines + new_lines), default=0) > 8192:
            return
        old = _outline(before)
        new = _outline(source)
        lost = changes_method and _lost_sibling(old, new, first, last, end, source)
    except (
        tokenize.TokenError,
        SyntaxError,
        ValueError,
        OverflowError,
        RecursionError,
    ):
        return

    if lost:
        raise ValueError(
            "文件预检未写入。替换覆盖了同类其他方法仍在调用的兄弟方法，"
            "且保留了目标方法的部分末尾。请用 search_code 定位目标声明，"
            "再用 read_file 核对边界，只改目标方法或同时更新调用方。"
        )
    if changes_method:
        _guard_duplicate(old, new, first, last, end)
    if not changes_class:
        return
    # 原类声明位于修改区之外。紧随其后的未编辑方法换了所属类。
    for line, original_owner in old.methods.items():
        if original_owner < first and line > last:
            current = new.methods.get(line + shift)
            if current is not None and first <= current <= end:
                raise ValueError(
                    "文件预检未写入。插入的顶层类改变了后续未编辑方法的归属。"
                    "原文件未变。请将新类放在完整类定义之外。若要移动方法，请读取并覆盖完整范围。"
                )
    # 保留的子类立即求值单一父类，且首次出现该符号就是继承处。其他绑定形式不推断。
    removed = {name for line, name in old.classes.items() if first <= line <= last}
    for line, base in old.bases.items():
        if (
            line > last
            and base in removed
            and not hasattr(builtins, base)
            and new.bases.get(line + shift) == base
            and new.first_use.get(base) == line + shift
        ):
            raise ValueError(
                "文件预检未写入。替换移除了后续类仍直接继承的父类定义。"
                "原文件未变。新增类型时请保留原父类，重命名时同时处理继承关系。"
            )
