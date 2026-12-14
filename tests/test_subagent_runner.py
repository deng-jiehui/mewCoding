"""Phase 12 T2：runner 两种形态 + 隔离装配。"""

from __future__ import annotations

import pytest
from pathlib import Path

from mewcode.config import Config
from mewcode.conversation import Conversation
from mewcode.permission.rules import RuleSet
from mewcode.providers.base import (
    Done,
    Provider,
    TextDelta,
    ToolCallDone,
    ToolUseBlock,
)
from mewcode.subagent.model import AgentRole
from mewcode.subagent.runner import (
    FORK_BOILERPLATE,
    RunnerDeps,
    launch_fork,
    launch_role,
    run_once,
)
from mewcode.tools.base import Tool, ToolContext, ToolResult
from mewcode.tools.registry import ToolRegistry

pytestmark = pytest.mark.asyncio


class FakeProvider(Provider):
    def __init__(self, scripts=()):
        self.scripts = list(scripts)
        self.seen_tools = None

    async def stream(self, messages, *, system=None, tools=None):
        self.seen_tools = [s.name for s in tools] if tools else []
        for ev in self.scripts.pop(0) if self.scripts else [Done("x", None)]:
            if isinstance(ev, BaseException):
                raise ev
            yield ev


class _T(Tool):
    def __init__(self, name):
        self.name = name

    async def run(self, ctx, **kw):
        return ToolResult("ok")


def _role(**kw):
    base = dict(
        name="explore", desc="d", source=Path("x.md"), layer="project",
        mtime=0.0,
    )
    base.update(kw)
    return AgentRole(**base)


def _deps(tmp_path, *, scripts=(), parent_allowed=None):
    cfg = Config(protocol="openai", model="m1", base_url="http://x",
                 api_key="k", model_tiers={"sonnet": "sonnet-x"})
    reg = ToolRegistry()
    for n in ("read_file", "run_command", "write_file", "agent", "skill"):
        reg.register(_T(n))
    parent_conv = Conversation()
    parent_conv.add("user", "第一句")
    parent_conv.add_assistant("答一")
    parent_conv.add("user", "第二句")
    parent_ctx = ToolContext(cwd=tmp_path, allowed_tools=parent_allowed)
    emitted = []
    factory_calls = []

    def factory(c):
        factory_calls.append(c.model)
        return FakeProvider(scripts)

    deps = RunnerDeps(
        registry=reg, config=cfg, provider=FakeProvider(scripts),
        provider_factory=factory, rules=RuleSet(),
        permission_ask=lambda t, d: None, hooks=None,
        emit=emitted.append, parent_ctx=parent_ctx, parent_conv=parent_conv,
    )
    return deps, emitted, factory_calls


class TestLaunchRole:
    async def test_terminal_text_returned(self, tmp_path):
        deps, *_ = _deps(tmp_path, scripts=[
            [TextDelta("探索完成"), Done("x", {"input_tokens": 5,
                                             "output_tokens": 3})],
        ])
        h = await launch_role(_role(), "看结构", deps)
        result = await run_once(h)
        assert result.status == "completed" and "探索完成" in result.output
        assert result.usage["input"] == 5 and result.usage["output"] == 3

    async def test_agent_skill_excluded(self, tmp_path):
        prov = FakeProvider()
        deps, *_ = _deps(tmp_path)
        deps.provider = prov
        h = await launch_role(_role(), "x", deps)
        names = [s.name for s in h.specs]
        assert "agent" not in names and "skill" not in names
        assert set(names) == {"read_file", "run_command", "write_file"}

    async def test_whitelist_narrows(self, tmp_path):
        deps, *_ = _deps(tmp_path)
        h = await launch_role(_role(tools=("read_file",)), "x", deps)
        assert [s.name for s in h.specs] == ["read_file"]
        assert h.ctx.allowed_tools == frozenset({"read_file"})

    async def test_disallowed_removed(self, tmp_path):
        deps, *_ = _deps(tmp_path)
        h = await launch_role(
            _role(disallowed=("run_command",)), "x", deps
        )
        assert "run_command" not in [s.name for s in h.specs]

    async def test_model_tier_uses_factory(self, tmp_path):
        deps, _, calls = _deps(tmp_path)
        await launch_role(_role(model="sonnet"), "x", deps)
        assert calls == ["sonnet-x"]  # model_tiers 解析

    async def test_model_inherit_shares_provider(self, tmp_path):
        deps, _, calls = _deps(tmp_path)
        h = await launch_role(_role(), "x", deps)
        assert calls == [] and h.provider is deps.provider

    async def test_dontask_is_permissive(self, tmp_path):
        deps, *_ = _deps(tmp_path)
        h = await launch_role(_role(permission_mode="permissive"), "x", deps)
        assert h.ctx.permission.mode == "permissive"

    async def test_default_mode_wraps_ask_with_tag(self, tmp_path):
        asked = []

        async def _ask(tool, detail):
            asked.append(tool)
            return "y"

        deps, emitted, _ = _deps(tmp_path)
        deps.permission_ask = lambda t, d: _ask(t, d)
        h = await launch_role(_role(), "x", deps)
        fut = h.ctx.permission_ask("run_command", "ls")
        assert (await fut) == "y" and asked == ["run_command"]
        assert any("[来自 SubAgent explore]" in e for e in emitted)

    async def test_rules_shared(self, tmp_path):
        deps, *_ = _deps(tmp_path)
        h = await launch_role(_role(), "x", deps)
        assert h.ctx.permission.rules is deps.rules

    async def test_exception_isolated(self, tmp_path):
        deps, *_ = _deps(tmp_path, scripts=[[RuntimeError("boom")]])
        deps.provider = FakeProvider([[RuntimeError("boom")]])
        h = await launch_role(_role(), "x", deps)
        result = await run_once(h)
        assert result.status == "failed" and "boom" in result.error


class TestLaunchFork:
    async def test_boilerplate_first_user(self, tmp_path):
        deps, *_ = _deps(tmp_path)
        h = launch_fork("新任务", deps)
        first = h.conv.messages[0]
        assert first.role == "user"
        assert first.content.startswith(FORK_BOILERPLATE)
        assert "第一句" in first.content  # 原文保留

    async def test_prefix_matches_parent(self, tmp_path):
        deps, *_ = _deps(tmp_path)
        h = launch_fork("新任务", deps)
        parent = deps.parent_conv.messages
        # 除首条（注了 boilerplate）与末尾（追加 prompt）外与父一致
        assert h.conv.messages[1:-1] == parent[1:]

    async def test_empty_parent_still_boilerplate(self, tmp_path):
        deps, *_ = _deps(tmp_path)
        deps.parent_conv = Conversation()
        h = launch_fork("任务", deps)
        assert len(h.conv.messages) == 1
        assert h.conv.messages[0].content.startswith(FORK_BOILERPLATE)

    async def test_agent_kept_in_specs_but_kind_marked(self, tmp_path):
        deps, *_ = _deps(tmp_path)
        h = launch_fork("x", deps)
        names = [s.name for s in h.specs]
        assert "agent" in names            # AC5：列表保留
        assert "skill" not in names        # skill 仍剔除
        assert h.ctx.subagent_kind == "fork"
        assert h.ctx.fork_marker is True

    async def test_parent_allowed_inherited(self, tmp_path):
        deps, *_ = _deps(tmp_path, parent_allowed=frozenset(
            {"read_file", "agent", "skill"}
        ))
        h = launch_fork("x", deps)
        names = {s.name for s in h.specs}
        assert names == {"read_file", "agent"}  # 父集 − {skill}

    async def test_dangling_tool_use_truncated(self, tmp_path):
        deps, *_ = _deps(tmp_path)
        deps.parent_conv.add_assistant(
            "", [ToolCallDone("i1", "read_file", {"path": "x"})]
        )
        h = launch_fork("x", deps)
        # 尾部悬空 tool_use 被截断
        last = h.conv.messages[-1]
        assert not (
            isinstance(last.content, list)
            and any(isinstance(b, ToolUseBlock) for b in last.content)
        )


@pytest.mark.parametrize("reason", ["unknown_tool", "max_iterations", "cancelled", "error", "truncated"])
async def test_result_preserves_stop_reason(tmp_path, reason):
    import asyncio
    from mewcode.errors import ProviderError

    calls = [ToolCallDone("call", "missing", {}), Done("tool_use", {})]
    scripts = {
        "unknown_tool": [calls, calls],
        "max_iterations": [calls],
        "cancelled": [[asyncio.CancelledError()]],
        "error": [[ProviderError("unavailable")]],
        "truncated": [[TextDelta("partial"), Done("length", {})]],
    }
    deps, *_ = _deps(tmp_path, scripts=scripts[reason])
    handle = await launch_role(_role(), "x", deps)
    if reason == "max_iterations":
        handle.max_iterations = 1
    result = await run_once(handle)
    assert result.stop_reason == reason
    assert result.status == ("failed" if reason in ("error", "truncated") else reason)
    if reason == "truncated":
        assert result.output == "partial"
