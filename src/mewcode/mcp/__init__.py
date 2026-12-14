"""MCP 客户端：transport / session / adapter / manager。

connect_all 批量连接：单 server 失败只收 warning 不影响其余；
aclose 统一清理（子进程终止、HTTP 连接池关闭、pending 兜底）。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Callable

from mewcode.mcp.adapter import McpTool
from mewcode.mcp.config import ServerConfig, load_mcp_servers
from mewcode.mcp.session import McpSession, McpToolInfo
from mewcode.mcp.transport import (
    HttpTransport,
    McpError,
    PendingMap,
    StdioTransport,
    Transport,
)

__all__ = [
    "HttpTransport",
    "McpError",
    "McpManager",
    "McpSession",
    "McpTool",
    "McpToolInfo",
    "PendingMap",
    "ServerConfig",
    "StdioTransport",
    "Transport",
    "connect_all",
    "load_mcp_servers",
]


@dataclass
class ServerHandle:
    """单个已连接 server 的句柄：配置 + 传输 + 会话 + 注册的工具。"""

    config: ServerConfig
    transport: Transport
    session: McpSession
    tools: list[McpTool] = field(default_factory=list)

    def stderr_tail(self, n: int = 5) -> list[str]:
        tail = getattr(self.transport, "stderr_tail", None)
        return tail(n) if tail else []


class McpManager:
    def __init__(self) -> None:
        self.handles: dict[str, ServerHandle] = {}
        self.warnings: list[str] = []

    async def aclose(self) -> None:
        for h in self.handles.values():
            try:
                await h.session.aclose()
            except Exception:
                pass  # 关闭失败静默：退出路径不放大故障


def _default_transport(cfg: ServerConfig, cwd) -> Transport:
    if cfg.type == "stdio":
        return StdioTransport(
            cfg.command or "", list(cfg.args), env=cfg.env, cwd=cwd
        )
    return HttpTransport(cfg.url or "", headers=cfg.headers)


async def connect_all(
    servers: dict[str, ServerConfig],
    registry,
    *,
    cwd=None,
    transport_factory: Callable[[ServerConfig], Transport] | None = None,
) -> McpManager:
    """批量连接并注册工具；单点故障只收 warning，继续下一个。"""
    from pathlib import Path  # 延迟：避免顶层环

    m = McpManager()
    factory = transport_factory or (
        lambda c: _default_transport(c, cwd or Path.cwd())
    )
    for name, cfg in servers.items():
        t = factory(cfg)
        session = McpSession(t, name, timeout=cfg.timeout)
        try:
            await t.start()
            await session.initialize()
            infos = await session.list_tools()
        except asyncio.CancelledError:
            await asyncio.gather(t.aclose(), m.aclose(), return_exceptions=True)
            raise
        except Exception as e:  # noqa: BLE001 —— 隔离单 server 故障
            tail = getattr(t, "stderr_tail", lambda n=5: [])(3)
            extra = f"；stderr: {' | '.join(tail)}" if tail else ""
            m.warnings.append(f"mcp {name}: {e}{extra}")
            try:
                await t.aclose()
            except Exception:
                pass
            continue
        handle = ServerHandle(cfg, t, session)
        for info in infos:
            tool = McpTool(name, info, session, allowed_read_only=info.name in cfg.read_only_tools)
            registry.register(tool)
            handle.tools.append(tool)
        m.handles[name] = handle
    return m
