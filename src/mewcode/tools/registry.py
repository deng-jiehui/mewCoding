"""工具注册中心：登记、查找、统一执行入口（校验/确认/超时/异常兜底/截断）。"""

from __future__ import annotations

import asyncio

from mewcode.providers.base import ToolSpec
from mewcode.tools.base import Tool, ToolContext, ToolResult

# 工具输出统一截断上限（spec §5）
MAX_LINES = 2000
MAX_BYTES = 30 * 1024


def truncate(text: str, max_lines: int = MAX_LINES, max_bytes: int = MAX_BYTES) -> str:
    """超长输出截断：先按行数、再按字节；截断后追加标注让模型知晓没看全。"""
    marks: list[str] = []
    out = text
    lines = text.splitlines()
    if len(lines) > max_lines:
        out = "\n".join(lines[:max_lines])
        marks.append(f"超过 {max_lines} 行")
    encoded = out.encode("utf-8", errors="replace")
    if len(encoded) > max_bytes:
        out = encoded[:max_bytes].decode("utf-8", errors="replace")
        marks.append(f"超过 {max_bytes // 1024}KB")
    if marks:
        out += f"\n… [输出已截断：{'，'.join(marks)}，剩余内容未返回]"
    return out


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def specs(self) -> list[ToolSpec]:
        return [t.spec() for t in self._tools.values()]

    def _validate(self, tool: Tool, arguments: dict) -> str | None:
        """按 JSON Schema 的 required 做必填校验，返回 None 表示通过。"""
        required = (tool.parameters or {}).get("required", [])
        missing = [k for k in required if k not in arguments]
        if missing:
            return f"缺少必填参数: {', '.join(missing)}"
        return None

    async def execute(
        self, ctx: ToolContext, name: str, arguments: dict
    ) -> ToolResult:
        """统一执行入口：任何失败都包装成 ToolResult(is_error=True) 回灌给模型。"""
        tool = self.get(name)
        if tool is None:
            known = ", ".join(sorted(self._tools)) or "（无）"
            return ToolResult(f"未知工具: {name}。可用工具: {known}", is_error=True)

        err = self._validate(tool, arguments or {})
        if err:
            return ToolResult(err, is_error=True)

        if tool.requires_confirmation:
            if ctx.confirm is None or not await ctx.confirm(
                tool.name, tool.confirm_text(arguments)
            ):
                return ToolResult("用户拒绝执行该操作", is_error=True)

        try:
            result = await asyncio.wait_for(
                tool.run(ctx, **arguments), timeout=tool.timeout
            )
        except (asyncio.TimeoutError, TimeoutError):
            return ToolResult(f"执行超时（{tool.timeout:.0f}s）", is_error=True)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 —— 兜底包装回灌，不向上抛
            return ToolResult(f"{type(e).__name__}: {e}", is_error=True)
        result.content = truncate(result.content)
        return result
