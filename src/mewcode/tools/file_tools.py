"""文件三件套：read_file / write_file / edit_file。"""

from __future__ import annotations

from pathlib import Path
import hashlib

from pydantic import BaseModel, Field

from mewcode.tools.base import Tool, ToolContext, ToolResult


def _resolve(ctx: ToolContext, path: str | Path) -> Path:
    """相对路径按 ctx.cwd（启动目录）解析。"""
    p = Path(path)
    return p if p.is_absolute() else ctx.cwd / p


def _is_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def _preserve_newlines(content: str, original: bytes) -> str:
    """替换内容沿用文件首次出现的换行；没有原换行时保留传入格式。"""
    first_lf = original.find(b"\n")
    if first_lf < 0:
        return content
    newline = "\r\n" if first_lf > 0 and original[first_lf - 1] == 13 else "\n"
    return content.replace("\r\n", "\n").replace("\n", newline)


class ReadFileParams(BaseModel):
    path: str = Field(description="文件路径（相对启动目录或绝对）")
    offset: int = Field(default=1, description="起始行号（1 基），默认 1")
    limit: int | None = Field(default=None, description="最多读取行数")


class ReadFileTool(Tool):
    name = "read_file"
    description = (
        "读取文本文件内容，带行号返回（cat -n 风格）。"
        "大文件用 offset/limit 分段读。"
        "读取文件内容首选本工具，不要用 run_command 执行 cat/type 等命令。"
    )
    params_model = ReadFileParams
    read_only = True

    async def run(
        self, ctx: ToolContext, path: str, offset: int = 1, limit: int | None = None
    ) -> ToolResult:
        p = _resolve(ctx, path)
        if not p.is_file():
            return ToolResult(f"文件不存在: {p}", is_error=True)
        data = p.read_bytes()
        if _is_binary(data):
            return ToolResult(f"二进制文件不支持读取: {p}", is_error=True)
        lines = data.decode("utf-8", errors="replace").splitlines()
        start = max(int(offset or 1) - 1, 0)
        end = None if limit is None else start + max(int(limit), 0)
        sel = lines[start:end]
        if not sel:
            if lines:
                return ToolResult(
                    f"offset 超出范围（文件共 {len(lines)} 行）", is_error=True
                )
            return ToolResult(
                f"{p}（空文件）", resource_hash=hashlib.sha256(data).hexdigest(),
            )
        body = "\n".join(f"{i + start + 1}│{line}" for i, line in enumerate(sel))
        header = f"{p}（共 {len(lines)} 行，显示 {start + 1}-{start + len(sel)}）\n"
        return ToolResult(
            header + body, resource_hash=hashlib.sha256(data).hexdigest(),
        )


class WriteFileParams(BaseModel):
    path: str = Field(description="文件路径（相对启动目录或绝对）")
    content: str = Field(description="完整文件内容")


class WriteFileTool(Tool):
    name = "write_file"
    description = "写入文件（覆盖式），自动创建父目录。改已有文件请优先用 edit_file。"
    params_model = WriteFileParams

    async def run(self, ctx: ToolContext, path: str, content: str) -> ToolResult:
        p = _resolve(ctx, path)
        p.parent.mkdir(parents=True, exist_ok=True)
        original = p.read_bytes() if p.is_file() else b""
        data = _preserve_newlines(str(content), original).encode("utf-8")
        p.write_bytes(data)
        return ToolResult(f"已写入 {p}（{len(data)} 字节）")


class EditFileParams(BaseModel):
    path: str = Field(description="文件路径（相对启动目录或绝对）")
    old_string: str = Field(description="要被替换的原文（须在文件中恰好出现一次）")
    new_string: str = Field(description="替换成的新内容")


class EditFileTool(Tool):
    name = "edit_file"
    description = (
        "按原文唯一匹配替换文件内容：old_string 必须在文件中恰好出现一次，"
        "否则报错让调用方补充上下文重试。"
        "调用本工具前必须先用 read_file 读过该文件。"
    )
    params_model = EditFileParams

    async def run(
        self, ctx: ToolContext, path: str, old_string: str, new_string: str
    ) -> ToolResult:
        p = _resolve(ctx, path)
        if not p.is_file():
            return ToolResult(f"文件不存在: {p}", is_error=True)
        original = p.read_bytes()
        text = original.decode("utf-8")
        old_string = _preserve_newlines(old_string, original)
        new_string = _preserve_newlines(new_string, original)
        if old_string == new_string:
            return ToolResult("old_string 与 new_string 相同，无变化。", is_error=True)
        n = text.count(old_string)
        if n == 0:
            return ToolResult(
                f"未找到原文：old_string 在 {p} 中不存在。"
                "请先用 read_file 确认实际内容（注意空白字符）。",
                is_error=True,
            )
        if n > 1:
            return ToolResult(
                f"old_string 在 {p} 中匹配 {n} 处，请增加上下文使其唯一。",
                is_error=True,
            )
        p.write_bytes(text.replace(old_string, new_string, 1).encode("utf-8"))
        return ToolResult(f"已更新 {p}")
