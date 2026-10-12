"""命令行入口：解析参数 → 加载配置 → 启动 TUI。"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from rich.console import Console

from mewcode import __version__
from mewcode.config import find_config_path, load_config
from mewcode.errors import ConfigError
from mewcode.permission import PermissionEngine
from mewcode.providers import create_provider
from mewcode.tools import default_registry


def main() -> None:
    parser = argparse.ArgumentParser(prog="mewcode", description="命令行 AI 编程助手")
    parser.add_argument("--config", metavar="PATH", help="配置文件路径")
    parser.add_argument("--version", action="version", version=f"mewcode {__version__}")
    args = parser.parse_args()

    stderr = Console(stderr=True)
    try:
        cfg = load_config(find_config_path(args.config))
    except ConfigError as e:
        stderr.print(f"[red]配置错误：{e}[/]")
        sys.exit(2)

    provider = create_provider(cfg)
    registry = default_registry()

    # 权限引擎：三层规则文件加载（会话层在内存，由 HITL 写入）
    cwd = Path.cwd()
    permission = PermissionEngine(cwd, mode=cfg.permission_mode)
    warnings = permission.load_rules(
        user=Path.home() / ".mewcode" / "rules.yaml",
        project=cwd / ".mewcode" / "rules.yaml",
        local=cwd / ".mewcode" / "rules.local.yaml",
    )
    for w in warnings:
        stderr.print(f"[yellow]规则文件警告：{w}[/]")

    # MCP：用户级 + 项目级两层合并（同名项目覆盖用户）
    from mewcode.mcp import connect_all, load_mcp_servers

    mcp_servers, mcp_warnings = load_mcp_servers(
        project=Path(args.config)
        if args.config
        else cwd / "mewcode.yaml",
        user=Path.home() / ".mewcode" / "config.yaml",
    )
    for w in mcp_warnings:
        stderr.print(f"[yellow]mcp 配置警告：{w}[/]")

    # 延迟导入：--version 等轻量路径不加载 TUI 依赖
    from mewcode.tui.app import run_repl

    async def _run() -> int:
        manager = await connect_all(mcp_servers, registry)
        for w in manager.warnings:
            stderr.print(f"[yellow]{w}[/]")
        for name, h in manager.handles.items():
            stderr.print(
                f"[dim]mcp: {name} ✓ {len(h.tools)} tools[/]"
            )
        try:
            return await run_repl(cfg, provider, registry, permission)
        finally:
            await manager.aclose()

    from mewcode.commands.base import CommandConflictError

    try:
        code = asyncio.run(_run())
    except KeyboardInterrupt:
        code = 130
    except CommandConflictError as e:
        # 命令名/别名撞车——启动期炸，不留到运行时
        stderr.print(f"[red]命令注册冲突：{e}[/]")
        code = 2
    sys.exit(code)


if __name__ == "__main__":
    main()
