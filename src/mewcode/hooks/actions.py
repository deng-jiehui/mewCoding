"""四种动作执行器：command/prompt/http/agent。

失败隔离在 engine 层负责——这里只管干活，异常向上抛。
"""

from __future__ import annotations

import re
import asyncio
from pathlib import Path

import httpx

from mewcode.hooks.model import Action
from mewcode.tools.process import command_sandbox_enabled, run_shell

_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")


def render_tmpl(tmpl: str, payload: dict) -> str:
    """{{field}} 按事件 payload 展开；字段缺失 → 空串。"""
    def rep(m: re.Match) -> str:
        v = payload.get(m.group(1))
        return "" if v is None else str(v)
    return _PLACEHOLDER.sub(rep, tmpl)


async def run_command(
    action: Action, payload: dict, cwd: Path,
) -> tuple[int, str, str]:
    """shell 子进程执行 → (exit_code, stdout, stderr)；超时返回 (-1,...,""。"""
    cmd = render_tmpl(action.run, payload)
    try:
        result = await run_shell(cmd, cwd, action.timeout, isolated=command_sandbox_enabled())
    except (asyncio.TimeoutError, TimeoutError):
        return -1, "", f"hook 命令超时（{action.timeout:g}s）"
    return result.exit_code, result.stdout, result.stderr


async def run_http(action: Action, payload: dict) -> int:
    """httpx 异步请求 → 状态码。异常向上抛由 engine 记日志。"""
    url = render_tmpl(action.url, payload)
    body = render_tmpl(action.body, payload) or None
    async with httpx.AsyncClient(timeout=action.timeout) as client:
        resp = await client.request(action.method, url, content=body)
        return resp.status_code
