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
from mewcode.permission.workspace import is_trusted_workspace
from mewcode.providers import create_provider
from mewcode.tools import default_registry


def main() -> None:
    parser = argparse.ArgumentParser(prog="mewcode", description="命令行 AI 编程助手")
    parser.add_argument("--config", metavar="PATH", help="配置文件路径")
    parser.add_argument("--version", action="version", version=f"mewcode {__version__}")
    parser.add_argument("-p", "--prompt", metavar="TEXT", help="单次非交互执行，输出 JSONL")
    parser.add_argument("--plan", action="store_true", help="单次执行只允许只读工具")
    parser.add_argument("--allow-tool", action="append", default=[], metavar="NAME",
                        help="非交互模式许可工具，可重复使用")
    args = parser.parse_args()
    if args.prompt is None and (args.plan or args.allow_tool):
        parser.error("--plan 和 --allow-tool 需要 --prompt")
    if args.prompt is not None and not args.prompt.strip():
        parser.error("--prompt 不能为空")

    stderr = Console(stderr=True)
    cwd, home = Path.cwd(), Path.home()
    trusted = is_trusted_workspace(cwd, home)
    try:
        if args.config:
            config_path = Path(args.config)
        elif trusted:
            config_path = find_config_path(None)
        else:
            config_path = home / ".mewcode/config.yaml"
            if not config_path.is_file() and (cwd / "mewcode.yaml").is_file():
                raise ConfigError("工作区尚未授信。可用 --config mewcode.yaml 显式选择项目配置")
        cfg = load_config(config_path)
    except ConfigError as e:
        stderr.print(f"[red]配置错误：{e}[/]")
        sys.exit(2)

    provider = create_provider(cfg)
    registry = default_registry(cfg.web_search)

    # 权限引擎：三层规则文件加载（会话层在内存，由 HITL 写入）
    permission = PermissionEngine(cwd, mode=cfg.permission_mode)
    warnings = permission.load_rules(
        user=home / ".mewcode" / "rules.yaml",
        project=cwd / ".mewcode" / "rules.yaml" if trusted else None,
        local=cwd / ".mewcode" / "rules.local.yaml" if trusted else None,
    )
    for w in warnings:
        stderr.print(f"[yellow]规则文件警告：{w}[/]")

    # MCP：用户级 + 项目级两层合并（同名项目覆盖用户）
    from mewcode.mcp import connect_all, load_mcp_servers

    mcp_servers, mcp_warnings = load_mcp_servers(
        project=(Path(args.config) if args.config else cwd / "mewcode.yaml") if trusted else None,
        user=home / ".mewcode" / "config.yaml",
    )
    for w in mcp_warnings:
        stderr.print(f"[yellow]mcp 配置警告：{w}[/]")

    # 延迟导入：--version 等轻量路径不加载 TUI 依赖
    async def _run() -> int:
        manager = await connect_all(mcp_servers, registry)
        for w in manager.warnings:
            stderr.print(f"[yellow]{w}[/]")
        for name, h in manager.handles.items():
            stderr.print(
                f"[dim]mcp: {name} ✓ {len(h.tools)} tools[/]"
            )
        try:
            if args.prompt is not None:
                from mewcode.headless import run_once

                return await run_once(
                    cfg, provider, registry, permission, args.prompt,
                    plan=args.plan, allowed=args.allow_tool, trusted=trusted,
                )
            from mewcode.tui.app import run_repl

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
