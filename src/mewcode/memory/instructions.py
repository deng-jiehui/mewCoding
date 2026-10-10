"""项目指令文件：三层 MEWCODE.md + @include 内联展开。

层序（高优先级在前）：项目根 → .mewcode/ → ~/.mewcode/。
@include 约束：深度 ≤5、visited 防环、resolve 必须留在本层根域内。
"""

from __future__ import annotations

import re
from pathlib import Path

from mewcode.sysprompt.modules import PromptModule

_INCLUDE_RE = re.compile(r"^@(\S+)\s*$", re.M)
MAX_DEPTH = 5


def _layers(cwd: Path, home: Path) -> list[tuple[Path, Path]]:
    """返回 (文件路径, 本层根域)。"""
    return [
        (cwd / "MEWCODE.md", cwd),
        (cwd / ".mewcode" / "MEWCODE.md", cwd),
        (home / ".mewcode" / "MEWCODE.md", home / ".mewcode"),
    ]


def load_instructions(cwd: Path, home: Path) -> list[PromptModule]:
    """三层加载拼 PromptModule 列表（extra_modules 用）；缺失/读失败跳过。"""
    blocks: list[PromptModule] = []
    for path, root in _layers(Path(cwd), Path(home)):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        expanded = _expand(
            text, path.parent, root, {path.resolve()}, 0
        )
        blocks.append(
            PromptModule(
                f"instr:{path.name}",
                f"# 项目指令（{path}）\n{expanded}",
                cache=False,
            )
        )
    return blocks


def _expand(
    text: str,
    base: Path,
    root: Path,
    visited: set[Path],
    depth: int,
) -> str:
    """展开 @relpath 行；跳过情形在行尾附注，不静默。"""
    root = root.resolve()

    def repl(m: re.Match) -> str:
        line = m.group(0)
        rel = m.group(1)
        if depth + 1 > MAX_DEPTH:
            return f"{line} [include 跳过：超深]"
        target = (base / rel).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            return f"{line} [include 跳过：越界]"
        if target in visited:
            return f"{line} [include 跳过：循环]"
        try:
            sub = target.read_text(encoding="utf-8")
        except OSError:
            return f"{line} [include 跳过：不存在]"
        return _expand(
            sub, target.parent, root, visited | {target}, depth + 1
        )

    return _INCLUDE_RE.sub(repl, text)
