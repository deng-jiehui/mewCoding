"""搜索工具：find_files（glob 找文件）+ search_code（正则搜内容）。"""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path

from pydantic import BaseModel, Field

from mewcode.tools.base import Tool, ToolContext, ToolResult

# 默认排除目录/模式（spec NFR-4）
EXCLUDE_DIRS = {
    ".git", ".mewcode", "node_modules", ".venv", "venv", "__pycache__",
    "dist", "build", ".pytest_cache", ".mypy_cache", ".idea",
}
_MAX_RESULTS = 500       # find_files 返回条数上限
_MAX_HITS = 2000         # search_code 命中条数上限
_MAX_FILE_BYTES = 1024 * 1024  # search_code 跳过超大文件


def _resolve(ctx: ToolContext, path: str | Path) -> Path:
    p = Path(path)
    return p if p.is_absolute() else ctx.cwd / p


def _excluded(path: Path, root: Path) -> bool:
    """路径任意一段命中排除目录或 *.egg-info 即排除。"""
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        parts = path.parts
    return any(p in EXCLUDE_DIRS or p.endswith(".egg-info") for p in parts)


def _within_search_root(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return False


def _rel(p: Path, cwd: Path) -> str:
    try:
        return str(p.relative_to(cwd))
    except ValueError:
        return str(p)


def _is_binary(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            return b"\x00" in f.read(8192)
    except OSError:
        return True  # 读不了的当二进制跳过


class FindFilesParams(BaseModel):
    pattern: str = Field(description="glob 模式，如 *.py、src/**/*.ts")
    path: str | None = Field(default=None, description="搜索根目录，默认启动目录")


class FindFilesTool(Tool):
    name = "find_files"
    description = (
        "按 glob 模式找文件（支持 ** 递归），返回相对路径列表。"
        "默认排除 .git/node_modules/.venv 等目录。"
        "找文件首选本工具，不要用 run_command 执行 ls/dir/find。"
    )
    params_model = FindFilesParams
    read_only = True

    async def run(
        self, ctx: ToolContext, pattern: str, path: str | None = None
    ) -> ToolResult:
        root = _resolve(ctx, path or ".")
        if not root.is_dir():
            return ToolResult(f"目录不存在: {root}", is_error=True)
        resolved_root = root.resolve()
        matches = sorted(
            p for p in root.glob(pattern)
            if p.is_file() and not _excluded(p, root) and _within_search_root(p, resolved_root)
        )
        if not matches:
            return ToolResult(f"无匹配文件（pattern={pattern}）")
        lines = [_rel(p, ctx.cwd) for p in matches[:_MAX_RESULTS]]
        out = "\n".join(lines)
        if len(matches) > _MAX_RESULTS:
            out += f"\n… 共 {len(matches)} 个匹配，仅显示前 {_MAX_RESULTS} 个"
        return ToolResult(out)


class SearchCodeParams(BaseModel):
    pattern: str = Field(description="正则表达式")
    path: str | None = Field(default=None, description="单个文件或搜索根目录，默认启动目录")
    include: str | None = Field(default=None, description="文件名 glob 过滤，如 *.py")


class SearchCodeTool(Tool):
    name = "search_code"
    description = (
        "按正则表达式搜索代码内容，返回 file:line: 内容 格式。"
        "可用 include 过滤文件名（glob）。默认排除 .git/node_modules/.venv 等。"
        "搜索代码内容首选本工具，不要用 run_command 执行 grep/findstr。"
    )
    params_model = SearchCodeParams
    read_only = True

    async def run(
        self, ctx: ToolContext, pattern: str, path: str | None = None,
        include: str | None = None,
    ) -> ToolResult:
        try:
            rx = re.compile(pattern)
        except re.error as e:
            return ToolResult(f"非法正则 {pattern!r}: {e}", is_error=True)
        root = _resolve(ctx, path or ".")
        # 显式指定文件时沿用目录搜索的过滤和大小限制，先检查解析后的真实目标。
        if root.is_file():
            workspace = ctx.cwd.resolve()
            if not _within_search_root(root, workspace) or _excluded(root.resolve(), workspace):
                return ToolResult("文件位于搜索范围外或已被排除", is_error=True)
            candidates = [root]
            root = ctx.cwd
        elif root.is_dir():
            candidates = sorted(root.rglob("*"))
        else:
            return ToolResult(f"文件或目录不存在: {root}", is_error=True)

        resolved_root = root.resolve()
        hits: list[str] = []
        for p in candidates:
            if len(hits) >= _MAX_HITS:  # 提前封顶
                break
            if not p.is_file() or _excluded(p, root) or not _within_search_root(p, resolved_root):
                continue
            if include and not fnmatch.fnmatch(p.name, include):
                continue
            if p.stat().st_size > _MAX_FILE_BYTES or _is_binary(p):
                continue
            try:
                lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            rel = _rel(p, ctx.cwd)
            for i, line in enumerate(lines, 1):
                if rx.search(line):
                    hits.append(f"{rel}:{i}: {line}")
                    if len(hits) >= _MAX_HITS:
                        break
        if not hits:
            return ToolResult(f"无匹配（pattern={pattern!r}）")
        return ToolResult("\n".join(hits))
