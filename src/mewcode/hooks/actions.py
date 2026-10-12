"""四种动作执行器：command/prompt/http/agent。

失败隔离在 engine 层负责——这里只管干活，异常向上抛。
"""

from __future__ import annotations

import locale
import re
import asyncio

import httpx

from mewcode.hooks.model import Action

_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")


def _decode(b: bytes) -> str:
    """子进程输出解码：utf-8 优先，失败回落系统编码（Windows GBK）。"""
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.decode(locale.getpreferredencoding(False), errors="replace")


def render_tmpl(tmpl: str, payload: dict) -> str:
    """{{field}} 按事件 payload 展开；字段缺失 → 空串。"""
    def rep(m: re.Match) -> str:
        v = payload.get(m.group(1))
        return "" if v is None else str(v)
    return _PLACEHOLDER.sub(rep, tmpl)


async def run_command(
    action: Action, payload: dict
) -> tuple[int, str, str]:
    """shell 子进程执行 → (exit_code, stdout, stderr)；超时返回 (-1,...,""。"""
    cmd = render_tmpl(action.run, payload)
    # shell 通道等价直接敲命令行——不经 argv 引号拼接，
    # 内嵌引号（-c "..." 等）由 shell 自身规则处理
    proc = await asyncio.create_subprocess_shell(
        cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(
            proc.communicate(), timeout=action.timeout
        )
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return -1, "", f"hook 命令超时（{action.timeout:g}s）"
    return (
        proc.returncode,
        _decode(out),
        _decode(err),
    )


async def run_http(action: Action, payload: dict) -> int:
    """httpx 异步请求 → 状态码。异常向上抛由 engine 记日志。"""
    url = render_tmpl(action.url, payload)
    body = render_tmpl(action.body, payload) or None
    async with httpx.AsyncClient(timeout=action.timeout) as client:
        resp = await client.request(action.method, url, content=body)
        return resp.status_code
