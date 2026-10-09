"""ToolRegistry 单测：执行兜底、校验、确认、超时、截断。"""

import asyncio
from pathlib import Path

import pytest
from pydantic import BaseModel

from mewcode.tools.base import Tool, ToolContext, ToolResult
from mewcode.tools.registry import ToolRegistry, truncate


class EchoParams(BaseModel):
    text: str


class EchoTool(Tool):
    name = "echo"
    description = "回显"
    params_model = EchoParams

    async def run(self, ctx, text):
        return ToolResult(f"echo:{text}")


class BoomTool(Tool):
    name = "boom"

    async def run(self, ctx):
        raise ValueError("炸了")


class SlowTool(Tool):
    name = "slow"
    timeout = 0.05

    async def run(self, ctx):
        await asyncio.sleep(10)
        return ToolResult("done")


class ReadOnlyTool(Tool):
    name = "ro"
    read_only = True

    async def run(self, ctx):
        return ToolResult("看了")


class DangerTool(Tool):
    """非只读工具（read_only=False）：plan 模式硬拦用例用。"""

    name = "danger"

    async def run(self, ctx):
        return ToolResult("执行了")


def ctx_with(**kw):
    return ToolContext(cwd=Path.cwd(), **kw)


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


async def test_permission_deny_short_circuits():
    """权限引擎 deny → ToolResult is_error，run() 不被调用。"""
    from mewcode.permission import PermissionEngine

    e = PermissionEngine(Path.cwd(), mode="strict")
    r = await reg(EchoTool()).execute(
        ctx_with(permission=e), "echo", {"text": "hi"}
    )
    assert r.is_error and "权限拒绝" in r.content


async def test_permission_allow_runs():
    from mewcode.permission import PermissionEngine, Rule

    e = PermissionEngine(Path.cwd(), mode="strict")
    e.rules.add_session(Rule("allow", "echo", "*", "session"))
    r = await reg(EchoTool()).execute(
        ctx_with(permission=e), "echo", {"text": "hi"}
    )
    assert r.content == "echo:hi"


async def test_permission_none_bypasses():
    """ctx.permission=None → 权限管线关闭，直接跑。"""
    r = await reg(EchoTool()).execute(ctx_with(), "echo", {"text": "hi"})
    assert r.content == "echo:hi"


def test_specs():
    specs = reg(EchoTool()).specs()
    assert specs[0].name == "echo"
    assert "text" in specs[0].parameters["properties"]
    assert "text" in specs[0].parameters["required"]


def test_specs_read_only_filter():
    r = reg(EchoTool(), ReadOnlyTool())
    assert [s.name for s in r.specs()] == ["echo", "ro"]
    assert [s.name for s in r.specs(read_only_only=True)] == ["ro"]


def test_is_read_only():
    r = reg(EchoTool(), ReadOnlyTool())
    assert r.is_read_only("ro") is True
    assert r.is_read_only("echo") is False
    assert r.is_read_only("ghost") is False  # 未知工具按非只读处理


async def test_plan_mode_blocks_non_readonly():
    ctx = ToolContext(cwd=Path.cwd(), allow_read_only=True)
    r = reg(EchoTool(), ReadOnlyTool(), DangerTool())

    blocked = await r.execute(ctx, "echo", {"text": "hi"})
    assert blocked.is_error and "计划模式" in blocked.content

    ok = await r.execute(ctx, "ro", {})
    assert ok.content == "看了"

    # 硬拦在权限管线之前：非只读工具不会触达 ask 回调
    ask_called = []

    def spy(n, d):
        ask_called.append(n)
        f = asyncio.get_running_loop().create_future()
        f.set_result("y")
        return f

    ctx2 = ToolContext(
        cwd=Path.cwd(), permission_ask=spy, allow_read_only=True
    )
    blocked2 = await r.execute(ctx2, "danger", {})
    assert blocked2.is_error and not ask_called


def test_default_tools_descriptions_carry_rules():
    """双重强化：六个工具的 description 须含各自规则关键词。"""
    from mewcode.tools import default_registry

    specs = {s.name: s.description for s in default_registry().specs()}
    assert "不要用 run_command" in specs["read_file"]
    assert "必须先用 read_file" in specs["edit_file"]
    assert "局部修改" in specs["write_file"] or "优先用 edit_file" in specs["write_file"]
    assert "专用工具无法完成" in specs["run_command"]
    assert "不要用 run_command" in specs["find_files"]
    assert "不要用 run_command" in specs["search_code"]


def test_truncate_lines():
    text = "\n".join(str(i) for i in range(3000))
    out = truncate(text, max_lines=100)
    assert "截断" in out and out.count("\n") < 110


def test_truncate_bytes():
    text = "x" * (40 * 1024)
    out = truncate(text, max_bytes=10 * 1024)
    assert "截断" in out and len(out.encode()) < 12 * 1024
