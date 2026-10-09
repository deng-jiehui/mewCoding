"""MCP 会话：initialize 握手 → tools/list → tools/call。

状态机：connecting → ready → closed。非 ready 调用直接抛错。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Literal

from mewcode import __version__
from mewcode.mcp.transport import PROTOCOL_VERSION, McpError, Transport

_HANDSHAKE_TIMEOUT = 15.0
_LIST_TIMEOUT = 15.0


@dataclass
class McpToolInfo:
    """tools/list 返回的单工具描述。"""

    name: str
    description: str = ""
    input_schema: dict = field(default_factory=dict)
    annotations: dict = field(default_factory=dict)

    @classmethod
    def parse(cls, raw: dict) -> "McpToolInfo":
        return cls(
            name=str(raw.get("name", "")),
            description=str(raw.get("description") or ""),
            input_schema=raw.get("inputSchema") or {},
            annotations=raw.get("annotations") or {},
        )


class McpSession:
    def __init__(
        self, transport: Transport, name: str = "", timeout: float = 60.0
    ) -> None:
        self.transport = transport
        self.name = name
        self.timeout = timeout  # tools/call 超时（每 server 可配）
        self.state: Literal["connecting", "ready", "closed"] = "connecting"
        self.protocol_version = PROTOCOL_VERSION
        self.server_info: dict = {}

    async def initialize(self) -> None:
        """三步握手：initialize → 采用 server 协议版本 → initialized 通知。"""
        res = await self.transport.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "mewcode", "version": __version__},
            },
            timeout=_HANDSHAKE_TIMEOUT,
        )
        # 版本协商：采用 server 返回值
        self.protocol_version = str(
            res.get("protocolVersion") or PROTOCOL_VERSION
        )
        self.server_info = res.get("serverInfo") or {}
        await self.transport.notify("notifications/initialized")
        self.state = "ready"

    async def list_tools(self) -> list[McpToolInfo]:
        self._require_ready()
        res = await self.transport.request(
            "tools/list", {}, timeout=_LIST_TIMEOUT
        )
        return [
            McpToolInfo.parse(t)
            for t in (res.get("tools") or [])
            if t.get("name")
        ]

    async def call_tool(self, name: str, arguments: dict) -> dict:
        self._require_ready()
        try:
            return await self.transport.request(
                "tools/call",
                {"name": name, "arguments": arguments},
                timeout=self.timeout,
            )
        except asyncio.TimeoutError as e:
            raise McpError(f"tools/call {name} 超时（{self.timeout:.0f}s）") from e

    async def aclose(self) -> None:
        self.state = "closed"
        await self.transport.aclose()

    def _require_ready(self) -> None:
        if self.state != "ready":
            raise McpError(f"mcp session {self.name!r} 未就绪（{self.state}）")
