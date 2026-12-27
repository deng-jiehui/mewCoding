"""搜索工具：find_files（glob 找文件）+ search_code（正则搜内容）。"""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path

from pydantic import BaseModel, Field

from mewcode.tools.base import Tool, ToolContext, ToolResult
from mewcode.tools.search_context import Locations
from mewcode.tools.source_page import DEFINITION

# 默认排除目录/模式（spec NFR-4）
EXCLUDE_DIRS = {
    ".git",
    ".mewcode",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    ".pytest_cache",
    ".mypy_cache",
    ".idea",
}
_MAX_RESULTS = 500  # find_files 返回条数上限
_MAX_HITS = 2000  # search_code 命中条数上限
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
        target = path.resolve()
        return target.is_relative_to(root) and not _excluded(target, root)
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
            p
            for p in root.glob(pattern)
            if p.is_file()
            and not _excluded(p, root)
            and _within_search_root(p, resolved_root)
        )
        if not matches:
            return ToolResult(f"无匹配文件（pattern={pattern}）")
        lines = [_rel(p, ctx.cwd) for p in matches[:_MAX_RESULTS]]
        out = "\n".join(lines)
        if len(matches) > _MAX_RESULTS:
            out += f"\n… 共 {len(matches)} 个匹配，仅显示前 {_MAX_RESULTS} 个"
        return ToolResult(out)


_PAGE = 40
_PAGE_BYTES = 8192
_PREVIEW = 420


def _preview(line: str, match: re.Match[str]) -> str:
    if len(line) <= _PREVIEW:
        return line
    start = min(max(0, match.start() - _PREVIEW // 3), len(line) - _PREVIEW)
    end = start + _PREVIEW
    return (
        ("…" if start else "")
        + line[start:end]
        + ("…" if end < len(line) else "")
        + " [单行已截短]"
    )


def _page(
    hits: list[tuple[bool, int, str]], offset: int, limit: int, locations: Locations
) -> ToolResult:
    # 排序只取决于搜索范围和命中集，翻页时改变 limit 也不会重复或漏看。
    capped = len(hits) > _MAX_HITS
    count = min(len(hits), _MAX_HITS)
    size = (
        f"超过 {count} 条，仅收集前 {count} 条，请缩小范围"
        if capped
        else f"共 {count} 条"
    )
    if offset > count:
        return ToolResult(f"offset 超出范围（{size}）", is_error=True)
    hits = hits[:count]
    if count > _PAGE:
        # 优先返回匹配符号本身的定义。同类命中按各文件的次序交替出现。
        hits.sort(key=lambda hit: (not hit[0], hit[1]))
    lines = []
    used = 0
    for _, _, text in hits[offset - 1 : offset - 1 + limit]:
        used += len(text.encode("utf-8", errors="replace")) + 1
        if lines and used > _PAGE_BYTES:
            break
        lines.append(text)
    next_offset = offset + len(lines)
    if guide := locations.annotate(lines, _PAGE_BYTES - used):
        lines.append(guide)
    if next_offset <= count:
        lines.append(
            f"… [{size}，继续用 offset={next_offset}，或用 path/include 缩小范围]"
        )
    elif capped:
        lines.append(f"… [{size}]")
    return ToolResult("\n".join(lines))


_LEADING_NAME = re.compile(r"^\^?(?:\\b)?([A-Za-z_]\w{3,79})(?=[\\.*+?$(\[{}])")
_KEYWORDS = frozenset(
    [
        "class",
        "const",
        "async",
        "from",
        "import",
        "function",
        "interface",
        "return",
        "else",
        "raise",
        "pass",
        "export",
        "static",
        "public",
        "private",
        "type",
        "struct",
        "enum",
        "await",
        "with",
        "while",
    ]
)


def _leading_name(pattern: str) -> str | None:
    """仅提取复杂表达式开头的标识符，不能把提示当成正则命中。"""
    match = _LEADING_NAME.match(pattern)
    if not match or match[1] in _KEYWORDS:
        return None
    return match[1]


def _attribute_hint(pattern: str) -> re.Pattern[str] | None:
    """短的属性链只尝试增减一个前导下划线。对象名、大小写和属性顺序必须相同。"""
    if not 5 <= len(pattern) <= 100:
        return None
    chain = pattern.removeprefix(r"\b").removesuffix(r"\b")
    parts = chain.split(r"\.")
    if (
        not 2 <= len(parts) <= 5
        or parts[0] in _KEYWORDS
        or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", parts[0])
        or not all(re.fullmatch(r"_?[A-Za-z][A-Za-z0-9_]*", p) for p in parts[1:])
    ):
        return None
    attributes = "".join(r"\._?" + p.removeprefix("_") for p in parts[1:])
    return re.compile(r"(?<!\w)" + parts[0] + attributes + r"(?!\w)")


def _phrase_hint(pattern: str) -> re.Pattern[str] | None:
    """仅为短的字面多词短语查找不同的命名写法，不解释用户正则。"""
    if not 6 <= len(pattern) <= 72 or not re.fullmatch(
        r"[a-zA-Z][a-zA-Z0-9]*(?:[ _-][a-zA-Z][a-zA-Z0-9]*){1,4}", pattern
    ):
        return None
    parts = re.split("[ _-]", pattern)
    if parts[0] in _KEYWORDS:
        return None
    body = r"[ \t_-]{0,3}".join(parts)
    return re.compile(
        r"(?<![a-z0-9])" + body + r"(?![a-z0-9])", re.IGNORECASE | re.ASCII
    )


class SearchCodeParams(BaseModel):
    pattern: str = Field(description="正则表达式")
    path: str | None = Field(
        default=None, description="单个文件或搜索根目录，默认启动目录"
    )
    include: str | None = Field(
        default=None, description="文件名或根目录相对路径 glob，如 *.py、src/*.py"
    )
    offset: int = Field(default=1, ge=1, description="起始命中序号，从 1 开始")
    limit: int = Field(
        default=_PAGE, ge=1, le=_MAX_HITS, description="最多返回的命中数"
    )


class SearchCodeTool(Tool):
    name = "search_code"
    description = (
        "按正则表达式搜索代码内容，返回 file:line: 内容 格式。"
        "匹配多时优先显示定义和不同文件，按提示翻页。默认排除 .git/node_modules/.venv 等。"
        "搜索代码内容首选本工具，不要用 run_command 执行 grep/findstr。"
    )
    params_model = SearchCodeParams
    read_only = True

    async def run(
        self,
        ctx: ToolContext,
        pattern: str,
        path: str | None = None,
        include: str | None = None,
        offset: int = 1,
        limit: int = _PAGE,
    ) -> ToolResult:
        try:
            rx = re.compile(pattern)
        except re.error as e:
            return ToolResult(f"非法正则 {pattern!r}: {e}", is_error=True)
        root = _resolve(ctx, path or ".")
        # 显式指定文件时沿用目录搜索的过滤和大小限制，先检查解析后的真实目标。
        if root.is_file():
            workspace = ctx.cwd.resolve()
            if not _within_search_root(root, workspace):
                return ToolResult("文件位于搜索范围外或已被排除", is_error=True)
            candidates = [root]
            root = ctx.cwd
        elif root.is_dir():
            candidates = sorted(root.rglob("*"))
        else:
            return ToolResult(f"文件或目录不存在: {root}", is_error=True)

        resolved_root = root.resolve()
        hits: list[tuple[bool, int, str]] = []
        variant = _attribute_hint(pattern) or _phrase_hint(pattern)
        identifier = None if variant else _leading_name(pattern)
        hints: list[str] = []
        locations = Locations()
        glob = (include or "").replace("\\", "/")
        for p in candidates:
            if len(hits) > _MAX_HITS:
                break
            if (
                not p.is_file()
                or _excluded(p, root)
                or not _within_search_root(p, resolved_root)
            ):
                continue
            name = _rel(p, root).replace("\\", "/") if "/" in glob else p.name
            if glob and not fnmatch.fnmatch(name, glob):
                continue
            try:
                if p.stat().st_size > _MAX_FILE_BYTES or _is_binary(p):
                    continue
                source = p.read_text(encoding="utf-8", errors="replace")
                lines = source.splitlines()
            except OSError:
                continue
            rel = _rel(p, ctx.cwd)
            positions = {}
            ranks = {True: 0, False: 0}
            for i, line in enumerate(lines, 1):
                match = rx.search(line)
                if match is None:
                    # 和真实命中使用同一次遍历、同一个文件作用域与过滤链。
                    if (
                        identifier
                        and not hits
                        and len(hints) < 3
                        and identifier in line
                    ):
                        declaration = DEFINITION.match(line[:256])
                        if declaration and declaration[1] == identifier:
                            hints.append(f"{rel}:{i}")
                            positions[i] = hints[-1]
                    elif (
                        variant
                        and not hits
                        and len(hints) < 3
                        and (other := variant.search(line[:2048]))
                    ):
                        hints.append(f"{rel}:{i} ({other[0]})")
                        positions[i] = hints[-1]
                    continue
                declaration = DEFINITION.match(line)
                is_def = bool(
                    declaration
                    and match.start() < declaration.end(1)
                    and match.end() > declaration.start(1)
                )
                text = f"{rel}:{i}: {_preview(line, match)}"
                positions[i] = text
                hits.append((is_def, ranks[is_def], text))
                ranks[is_def] += 1
                if len(hits) > _MAX_HITS:
                    break
            locations.collect(p, source, positions)
        if not hits:
            message = f"无匹配（pattern={pattern!r}）"
            if re.fullmatch(
                r"""[rR](?:'[^'\r\n]+'|"[^"\r\n]+")[ \t]*,?""", pattern.strip()
            ):
                message += (
                    "\n若要搜索正则本身，请直接传 pattern，"
                    "移除 Python 字符串的 r 前缀、外层引号及末尾逗号。"
                )
            if hints:
                label = "近似写法" if variant else "同名声明"
                message += (
                    f"\n{label}提示（非正则命中）："
                    + "、".join(hints)
                    + "。可用 read_file 的 offset 跳转到对应行。"
                )
                if guide := locations.annotate(hints, 720):
                    message += "\n" + guide
            elif identifier:
                message += f"\n可先单独搜索标识符 {identifier}，再检查实际写法。"
            if (
                not hints
                and "/" in glob
                and root != ctx.cwd
                and glob.startswith(
                    _rel(root, ctx.cwd).replace("\\", "/").rstrip("/") + "/"
                )
            ):
                message += (
                    "\ninclude 应相对 path 指定的目录，检查是否重复填写目录前缀。"
                )
            return ToolResult(message)
        return _page(hits, offset, limit, locations)
