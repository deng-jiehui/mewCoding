"""ToolRegistry 单测：执行兜底、校验、确认、超时、截断。"""

import asyncio
from pathlib import Path

import pytest

from mewcode.tools.base import Tool, ToolContext, ToolResult
from mewcode.tools.registry import ToolRegistry, truncate


class EchoTool(Tool):
    name = "echo"
    description = "回显"
    parameters = {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    }

    async def run(self, ctx, text):
        return ToolResult(f"echo:{text}")


class BoomTool(Tool):
    name = "boom"
    parameters = {"type": "object"}

    async def run(self, ctx):
        raise ValueError("炸了")


class SlowTool(Tool):
    name = "slow"
    timeout = 0.05
    parameters = {"type": "object"}

    async def run(self, ctx):
        await asyncio.sleep(10)
        return ToolResult("done")


class DangerTool(Tool):
    name = "danger"
    parameters = {"type": "object"}
    requires_confirmation = True

    def confirm_text(self, arguments):
        return "危险操作"

    async def run(self, ctx):
        return ToolResult("执行了")


def ctx_with(confirm=None):
    return ToolContext(cwd=Path.cwd(), confirm=confirm)


def reg(*tools):
    r = ToolRegistry()
    for t in tools:
        r.register(t)
    return r


async def test_execute_ok():
    r = await reg(EchoTool()).execute(ctx_with(), "echo", {"text": "hi"})
    assert r == ToolResult("echo:hi")


async def test_unknown_tool():
    r = await reg(EchoTool()).execute(ctx_with(), "nope", {})
    assert r.is_error and "未知工具" in r.content


async def test_missing_required_param():
    r = await reg(EchoTool()).execute(ctx_with(), "echo", {})
    assert r.is_error and "text" in r.content


async def test_exception_wrapped():
    r = await reg(BoomTool()).execute(ctx_with(), "boom", {})
    assert r.is_error and "ValueError" in r.content and "炸了" in r.content


async def test_timeout():
    r = await reg(SlowTool()).execute(ctx_with(), "slow", {})
    assert r.is_error and "超时" in r.content


async def test_confirm_reject_and_accept():
    r = reg(DangerTool())
    r1 = await r.execute(ctx_with(confirm=lambda n, d: asyncio.sleep(0, False)), "danger", {})
    assert r1.is_error and "拒绝" in r1.content

    async def yes(n, d):
        assert d == "危险操作"
        return True

    r2 = await r.execute(ctx_with(confirm=yes), "danger", {})
    assert not r2.is_error and r2.content == "执行了"


async def test_no_confirm_callback_means_deny():
    r = await reg(DangerTool()).execute(ctx_with(confirm=None), "danger", {})
    assert r.is_error


def test_specs():
    specs = reg(EchoTool()).specs()
    assert specs[0].name == "echo"
    assert specs[0].parameters["required"] == ["text"]


def test_truncate_lines():
    text = "\n".join(str(i) for i in range(3000))
    out = truncate(text, max_lines=100)
    assert "截断" in out and out.count("\n") < 110


def test_truncate_bytes():
    text = "x" * (40 * 1024)
    out = truncate(text, max_bytes=10 * 1024)
    assert "截断" in out and len(out.encode()) < 12 * 1024
