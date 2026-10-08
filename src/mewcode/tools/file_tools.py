"""文件三件套：read_file / write_file / edit_file。"""

from __future__ import annotations

from pathlib import Path

from mewcode.tools.base import Tool, ToolContext, ToolResult


def _resolve(ctx: ToolContext, path: str | Path) -> Path:
    """相对路径按 ctx.cwd（启动目录）解析。"""
    p = Path(path)
    return p if p.is_absolute() else ctx.cwd / p


def _is_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


class ReadFileTool(Tool):
    name = "read_file"
    description = (
        "读取文本文件内容，带行号返回（cat -n 风格）。"
        "大文件用 offset/limit 分段读。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "文件路径（相对启动目录或绝对）"},
            "offset": {"type": "integer", "description": "起始行号（1 基），默认 1"},
            "limit": {"type": "integer", "description": "最多读取行数"},
        },
        "required": ["path"],
    }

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
            return ToolResult(f"{p}（空文件）")
        body = "\n".join(f"{i + start + 1}│{line}" for i, line in enumerate(sel))
        header = f"{p}（共 {len(lines)} 行，显示 {start + 1}-{start + len(sel)}）\n"
        return ToolResult(header + body)


class WriteFileTool(Tool):
    name = "write_file"
    description = "写入文件（覆盖式），自动创建父目录。改已有文件请优先用 edit_file。"
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "文件路径（相对启动目录或绝对）"},
            "content": {"type": "string", "description": "完整文件内容"},
        },
        "required": ["path", "content"],
    }

    async def run(self, ctx: ToolContext, path: str, content: str) -> ToolResult:
        p = _resolve(ctx, path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(content), encoding="utf-8")
        return ToolResult(f"已写入 {p}（{len(str(content).encode('utf-8'))} 字节）")


class EditFileTool(Tool):
    name = "edit_file"
    description = (
        "按原文唯一匹配替换文件内容：old_string 必须在文件中恰好出现一次，"
        "否则报错让调用方补充上下文重试。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "文件路径（相对启动目录或绝对）"},
            "old_string": {"type": "string", "description": "要被替换的原文（须唯一）"},
            "new_string": {"type": "string", "description": "替换成的新内容"},
        },
        "required": ["path", "old_string", "new_string"],
    }

    async def run(
        self, ctx: ToolContext, path: str, old_string: str, new_string: str
    ) -> ToolResult:
        p = _resolve(ctx, path)
        if not p.is_file():
            return ToolResult(f"文件不存在: {p}", is_error=True)
        text = p.read_text(encoding="utf-8")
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
        p.write_text(text.replace(old_string, new_string, 1), encoding="utf-8")
        return ToolResult(f"已更新 {p}")
