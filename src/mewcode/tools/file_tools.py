"""文件三件套：read_file / write_file / edit_file。"""

from __future__ import annotations

import os

from pydantic import BaseModel, Field

from mewcode.turn import MAX_SNAPSHOT_BYTES
from mewcode.tools.base import Tool, ToolContext, ToolResult
from mewcode.tools.workspace_io import WorkspaceFile, open_workspace_file


def _is_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def _write_text(ctx: ToolContext, file: WorkspaceFile, content: str, before: bytes | None) -> None:
    after = content.replace("\n", os.linesep).encode("utf-8")
    file.stream.seek(0)
    file.stream.write(after)
    file.stream.truncate()
    file.stream.flush()
    turn = ctx.turn
    if turn is None:
        return
    if max(len(before or b""), len(after)) <= MAX_SNAPSHOT_BYTES:
        turn.remember(file.root, file.path, before, after)
    else:
        turn.omit(file.root, file.path)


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
        try:
            with open_workspace_file(ctx.cwd, path) as file:
                p, data = file.path, file.stream.read()
        except FileNotFoundError:
            return ToolResult(f"文件不存在: {path}", is_error=True)
        except (OSError, ValueError, RuntimeError) as error:
            return ToolResult(str(error), is_error=True)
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
            return ToolResult(f"{p}（空文件）")
        body = "\n".join(f"{i + start + 1}│{line}" for i, line in enumerate(sel))
        header = f"{p}（共 {len(lines)} 行，显示 {start + 1}-{start + len(sel)}）\n"
        return ToolResult(header + body)


class WriteFileParams(BaseModel):
    path: str = Field(description="文件路径（相对启动目录或绝对）")
    content: str = Field(description="完整文件内容")


class WriteFileTool(Tool):
    name = "write_file"
    description = "写入文件（覆盖式），自动创建父目录。改已有文件请优先用 edit_file。"
    params_model = WriteFileParams

    async def run(self, ctx: ToolContext, path: str, content: str) -> ToolResult:
        try:
            with open_workspace_file(ctx.cwd, path, writable=True, create=True) as file:
                before = None
                if ctx.turn is not None and not file.created:
                    before = file.stream.read(MAX_SNAPSHOT_BYTES + 1)
                _write_text(ctx, file, content, before)
                return ToolResult(f"已写入 {file.path}（{len(content.encode('utf-8'))} 字节）")
        except (OSError, ValueError, RuntimeError) as error:
            return ToolResult(str(error), is_error=True)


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
        if old_string == new_string:
            return ToolResult("old_string 与 new_string 相同，无变化。", is_error=True)
        try:
            with open_workspace_file(ctx.cwd, path, writable=True) as file:
                before = file.stream.read()
                text = before.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
                n = text.count(old_string)
                if n == 0:
                    return ToolResult(
                        f"未找到原文：old_string 在 {file.path} 中不存在。"
                        "请先用 read_file 确认实际内容（注意空白字符）。",
                        is_error=True,
                    )
                if n > 1:
                    return ToolResult(
                        f"old_string 在 {file.path} 中匹配 {n} 处，请增加上下文使其唯一。",
                        is_error=True,
                    )
                _write_text(ctx, file, text.replace(old_string, new_string, 1), before)
                return ToolResult(f"已更新 {file.path}")
        except FileNotFoundError:
            return ToolResult(f"文件不存在: {path}", is_error=True)
        except (OSError, ValueError, RuntimeError) as error:
            return ToolResult(str(error), is_error=True)
