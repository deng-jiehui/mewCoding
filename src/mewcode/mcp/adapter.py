"""McpTool 适配层：远端工具包装为本地 Tool 接口，注册进 ToolRegistry。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from mewcode.tools.base import Tool, ToolContext, ToolResult

if TYPE_CHECKING:
    from mewcode.mcp.session import McpSession, McpToolInfo

_EMPTY_SCHEMA = {"type": "object", "properties": {}}


class McpTool(Tool):
    """单个远端 MCP 工具的本地代理。

    params_model=None：inputSchema 是远端动态 schema，跳过本地校验，
    原始 arguments 直传 tools/call（远端校验失败会以 isError 回灌）。
    """

    def __init__(
        self, server: str, info: "McpToolInfo", session: "McpSession", *,
        allowed_read_only: bool = False,
    ) -> None:
        self._server = server
        self._info = info
        self._session = session
        self.name = f"mcp__{server}__{info.name}"
        self.description = info.description or f"[mcp:{server}/{info.name}]"
        self.params_model = None
        # 远端注解映射只读性；缺省保守 False（串行 + Plan Mode 拒绝）
        self.read_only = allowed_read_only and info.annotations.get("readOnlyHint") is True
        self.sandbox_path_param = None  # 无本地路径概念
        self.timeout = session.timeout

    @property
    def parameters(self) -> dict:
        return self._info.input_schema or _EMPTY_SCHEMA

    def rule_arg(self, arguments: dict) -> str:
        """权限规则匹配值：参数紧凑 JSON 串（排序键，确定性输出）。"""
        return json.dumps(
            arguments or {}, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False,
        )

    async def run(self, ctx: ToolContext, arguments: dict) -> ToolResult:
        try:
            res = await self._session.call_tool(
                self._info.name, arguments or {}
            )
        except Exception as e:  # noqa: BLE001 —— 断连/超时/RPC 错误统一回灌
            return ToolResult(f"mcp: {e}", is_error=True)
        parts = []
        for block in res.get("content") or []:
            btype = block.get("type")
            if btype == "text":
                parts.append(str(block.get("text", "")))
            else:
                parts.append(f"[mcp:{btype} 内容]")
        return ToolResult(
            "\n".join(parts) or "(无输出)",
            is_error=bool(res.get("isError")),
        )
