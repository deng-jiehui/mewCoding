"""Hook 接线测试：registry.execute 两处挂点 + deny 拦截 + 无 hooks 回归。"""

import pytest

from mewcode.hooks.engine import HookEngine
from mewcode.tools.base import Tool, ToolContext, ToolResult
from mewcode.tools.registry import ToolRegistry


class _T(Tool):
    def __init__(self, name="t"):
        self.name = name
        self.ran = 0

    async def run(self, ctx, **kw):
        self.ran += 1
        return ToolResult("ok")


class StubHooks:
    """记录调用序的伪引擎。"""

    def __init__(self, deny=None):
        self.deny = deny
        self.calls = []

    async def tool_pre(self, name, args, arg):
        self.calls.append(("pre", name, arg))
        return self.deny

    async def fire(self, event, payload):
        self.calls.append((event, payload.get("tool")))


async def test_pre_post_both_fired(tmp_path):
    reg = ToolRegistry()
    t = _T()
    reg.register(t)
    hooks = StubHooks()
    ctx = ToolContext(cwd=tmp_path, hooks=hooks)
    await reg.execute(ctx, "t", {})
    assert hooks.calls[0][0] == "pre"
    assert hooks.calls[1] == ("tool_post", "t")


async def test_deny_blocks_run(tmp_path):
    reg = ToolRegistry()
    t = _T()
    reg.register(t)
    hooks = StubHooks(deny="不许动")
    ctx = ToolContext(cwd=tmp_path, hooks=hooks)
    r = await reg.execute(ctx, "t", {})
    assert r.is_error and "hook 拦截" in r.content and "不许动" in r.content
    assert t.ran == 0  # run 未被调用
    assert hooks.calls == [("pre", "t", None)]  # post 也没到


async def test_no_hooks_regression(tmp_path):
    reg = ToolRegistry()
    t = _T()
    reg.register(t)
    r = await reg.execute(ToolContext(cwd=tmp_path), "t", {})
    assert not r.is_error and t.ran == 1


async def test_real_engine_in_execute(tmp_path, monkeypatch):
    """真实 engine 走通 execute：yaml 拦截规则 → run 不被调用。"""
    # This test validates hook interception, not host sandbox availability.
    monkeypatch.setenv("MEWCODE_COMMAND_SANDBOX", "off")
    (tmp_path / "hooks.yaml").write_text(
        "hooks:\\n"
        "  - event: tool_pre\\n"
        "    action:\\n"
        "      type: command\\n"
        "      run: exit 1\\n"
        '      deny: "被 hook 拦"\\n',
        encoding="utf-8",
    )
    logs = []
    e = HookEngine([tmp_path / "hooks.yaml"], logs.append)
    reg = ToolRegistry()
    t = _T()
    reg.register(t)
    ctx = ToolContext(cwd=tmp_path, hooks=e)
    r = await reg.execute(ctx, "t", {})
    assert r.is_error and "被 hook 拦" in r.content and t.ran == 0
