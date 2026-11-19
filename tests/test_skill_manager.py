"""SkillManager 测试：激活/白名单/fork/热更新/白名单双闸/reminder。"""

import os

import pytest

from mewcode.config import Config
from mewcode.conversation import Conversation, align_seed as _align_seed
from mewcode.providers.base import (
    Done,
    Message,
    Provider,
    TextDelta,
    ToolResultBlock,
    ToolUseBlock,
)
from mewcode.skills import scan_layers
from mewcode.skills.manager import SkillManager
from mewcode.skills.tool import SkillTool
from mewcode.sysprompt.reminders import (
    ChainReminder,
    PlanModeReminder,
    SkillReminder,
)
from mewcode.tools.base import Tool, ToolContext, ToolResult
from mewcode.tools.registry import ToolRegistry

KNOWN = {"run_command", "read_file", "write_file"}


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


def _md(name, desc="desc", extra="", body="SOP 正文"):
    return f"---\nname: {name}\ndescription: {desc}\n{extra}---\n{body}\n"


def _env(tmp_path, skills=None, scripts=None):
    conv = Conversation()
    cfg = Config(protocol="openai", model="m1", base_url="http://x",
                 api_key="k")
    reg = ToolRegistry()
    for n in KNOWN:
        reg.register(_T(n))
    reg.register(SkillTool.__new__(SkillTool))  # 占位注册名即可
    reg._tools["skill"].name = "skill"
    called = {}

    def factory(c):
        called["cfg"] = c
        return FakeProvider(scripts)

    bdir = tmp_path / "builtin"
    bdir.mkdir()
    for fname, content in (skills or {}).items():
        (bdir / fname).write_text(content, encoding="utf-8")
    index, errors = scan_layers([("builtin", bdir)], KNOWN)
    mgr = SkillManager(reg, cfg, factory, conv, index, errors, KNOWN)
    return mgr, reg, conv, cfg, called


class TestActivate:
    async def test_activate_renders_sops(self, tmp_path):
        mgr, *_ = _env(tmp_path, {"x.md": _md("x", body="做 {{args}}")})
        skill, msg = await mgr.activate("x", "提交")
        assert skill and "已激活" in msg
        assert "做 提交\n" in mgr.rendered_sops()
        assert 'name="x" status="active"' in mgr.rendered_sops()

    async def test_activate_unknown(self, tmp_path):
        mgr, *_ = _env(tmp_path, {"x.md": _md("x")})
        skill, msg = await mgr.activate("nope")
        assert skill is None and "未知 skill" in msg and "x" in msg

    async def test_hot_reload(self, tmp_path):
        mgr, *_ = _env(tmp_path, {"x.md": _md("x", body="旧版")})
        await mgr.activate("x")
        p = tmp_path / "builtin" / "x.md"
        p.write_text(_md("x", body="新版"), encoding="utf-8")
        os.utime(p, (p.stat().st_mtime + 5, p.stat().st_mtime + 5))
        skill, _ = await mgr.activate("x")
        assert "新版\n" in mgr.rendered_sops()
        assert "旧版" not in mgr.rendered_sops()


class TestWhitelist:
    async def test_union_plus_skill_tool(self, tmp_path):
        mgr, *_ = _env(tmp_path, {
            "a.md": _md("a", extra="tools: [run_command]\n"),
            "b.md": _md("b", extra="tools: [read_file]\n"),
        })
        await mgr.activate("a")
        await mgr.activate("b")

        assert mgr.allowed() == frozenset(
            {"run_command", "read_file", "skill"}
        )

    async def test_no_whitelist_no_narrow(self, tmp_path):
        mgr, *_ = _env(tmp_path, {"x.md": _md("x")})
        await mgr.activate("x")
        assert mgr.allowed() is None

    async def test_mixed_whitelist(self, tmp_path):
        mgr, *_ = _env(tmp_path, {
            "a.md": _md("a", extra="tools: [run_command]\n"),
            "b.md": _md("b"),  # 无白名单
        })
        await mgr.activate("a")
        await mgr.activate("b")
        assert mgr.allowed() == frozenset({"run_command", "skill"})

    async def test_execute_hard_block(self, tmp_path):
        reg = ToolRegistry()
        reg.register(_T("a"))
        reg.register(_T("b"))
        ctx = ToolContext(cwd=tmp_path, allowed_tools=frozenset({"a"}))
        r = await reg.execute(ctx, "b", {})
        assert r.is_error and "白名单" in r.content
        r2 = await reg.execute(ctx, "a", {})
        assert not r2.is_error

    def test_specs_filtered(self, tmp_path):
        reg = ToolRegistry()
        reg.register(_T("a"))
        reg.register(_T("b"))
        names = [s.name for s in reg.specs_filtered(
            allowed=frozenset({"a"}))]
        assert names == ["a"]
        assert len(reg.specs_filtered()) == 2


class TestClearActive:
    async def test_clear_removes_script_tools(self, tmp_path):
        d = tmp_path / "builtin" / "myskill"
        (d / "tools").mkdir(parents=True)
        (d / "SKILL.md").write_text(
            _md("myskill"), encoding="utf-8"
        )
        (d / "tools" / "echo.json").write_text("{}")
        (d / "tools" / "echo.py").write_text("print('x')")
        index, _ = scan_layers([("builtin", tmp_path / "builtin")], KNOWN)
        reg = ToolRegistry()
        conv = Conversation()
        cfg = Config(protocol="openai", model="m", base_url="h", api_key="k")
        mgr = SkillManager(reg, cfg, lambda c: FakeProvider(), conv,
                           index, [], KNOWN)
        await mgr.activate("myskill")
        assert reg.get("echo") is not None
        mgr.clear_active()
        assert reg.get("echo") is None and mgr.rendered_sops() is None


class TestDeactivate:
    async def test_deactivate_removes_only_named_skill(self, tmp_path):
        mgr, reg, conv, *_ = _env(tmp_path, {
            "a.md": _md("a", body="A", extra="tools: [run_command]\n"),
            "b.md": _md("b", body="B", extra="tools: [read_file]\n"),
        })
        await mgr.activate("a")
        await mgr.activate("b")

        ok, message = mgr.deactivate("a")

        assert ok and "已退出" in message
        assert mgr.active_names() == {"b"}
        assert "B\n" in mgr.rendered_sops()
        assert 'name="a"' not in mgr.rendered_sops()
        assert mgr.allowed() == frozenset({"read_file", "skill"})

    async def test_deactivate_unknown_is_noop(self, tmp_path):
        mgr, *_ = _env(tmp_path, {"a.md": _md("a")})

        ok, message = mgr.deactivate("missing")

        assert not ok and "未激活" in message

    async def test_skill_tool_supports_deactivate_operation(self, tmp_path):
        mgr, reg, *_ = _env(tmp_path, {"a.md": _md("a", body="A")})
        await mgr.activate("a")

        result = await SkillTool(mgr).run(
            ToolContext(cwd=tmp_path), name="a", operation="deactivate",
        )

        assert not result.is_error
        assert mgr.active_names() == set()


class TestReminders:
    async def test_chain_and_skill(self, tmp_path):
        mgr, *_ = _env(tmp_path, {"x.md": _md("x", body="守则")})
        chain = ChainReminder([PlanModeReminder(), SkillReminder(mgr)])
        text = chain.reminder_for(1)
        assert "PLAN MODE" in text and "守则" not in text
        await mgr.activate("x")
        text = chain.reminder_for(2)
        assert "PLAN" in text and "守则" in text

    def test_skill_reminder_none(self, tmp_path):
        mgr, *_ = _env(tmp_path)
        assert SkillReminder(mgr).reminder_for(1) is None


class TestAlignSeed:
    def _conv(self):
        conv = Conversation()
        conv.add("user", "q1")
        conv.add("assistant", [ToolUseBlock("id1", "run_command", {})])
        conv.add("user", [ToolResultBlock("id1", "ok", False)])
        conv.add("user", "q2")
        return conv.messages

    def test_boundary_extends_past_tool_result(self):
        msgs = self._conv()
        seed = _align_seed(msgs, 2)
        # 首条 tool_result 型 → 向前扩展到 q1
        assert seed[0].content == "q1" and len(seed) == 4

    def test_boundary_past_assistant(self):
        msgs = self._conv()
        seed = _align_seed(msgs, 3)
        assert seed[0].content == "q1"

    def test_clean_slice_unchanged(self):
        msgs = self._conv()
        seed = _align_seed(msgs, 1)
        assert len(seed) == 1 and seed[0].content == "q2"

    def test_zero(self):
        assert _align_seed(self._conv(), 0) == []


class TestFork:
    async def test_run_fork_returns_text(self, tmp_path):
        mgr, *_ = _env(
            tmp_path,
            {"t.md": _md("t", extra="mode: fork\n")},
            scripts=[[TextDelta("fork输出"), Done("x", None)]],
        )
        skill, _ = await mgr.activate("t")
        out = await mgr.run_fork(skill, "", ToolContext(cwd=tmp_path))
        assert out == "fork输出"

    async def test_fork_excludes_skill_tool(self, tmp_path):
        prov = FakeProvider([[Done("x", None)]])
        mgr, *_ = _env(
            tmp_path, {"t.md": _md("t", extra="mode: fork\n")}
        )
        skill, _ = await mgr.activate("t")
        called = {}

        def factory(c):
            called["prov"] = prov
            return prov

        mgr._provider_factory = factory
        await mgr.run_fork(skill, "", ToolContext(cwd=tmp_path))
        assert "skill" not in prov.seen_tools

    async def test_fork_model_override(self, tmp_path):
        mgr, reg, conv, cfg, called = _env(
            tmp_path,
            {"t.md": _md("t", extra="mode: fork\nmodel: m2\n")},
            scripts=[[Done("x", None)]],
        )
        skill, _ = await mgr.activate("t")
        await mgr.run_fork(skill, "", ToolContext(cwd=tmp_path))
        assert called["cfg"].model == "m2"


class TestSkillTool:
    async def test_shared_result_has_sop(self, tmp_path):
        mgr, *_ = _env(tmp_path, {"x.md": _md("x", body="做 {{args}}")})
        tool = SkillTool(mgr)
        r = await tool.run(ToolContext(cwd=tmp_path), name="x", args="提交")
        assert not r.is_error and "做 提交" in r.content

    async def test_fork_result_wraps_summary(self, tmp_path):
        mgr, *_ = _env(
            tmp_path,
            {"t.md": _md("t", extra="mode: fork\n")},
            scripts=[[TextDelta("摘要"), Done("x", None)]],
        )
        tool = SkillTool(mgr)
        r = await tool.run(ToolContext(cwd=tmp_path), name="t")
        assert "独立执行结果" in r.content and "摘要" in r.content

    async def test_unknown_is_error(self, tmp_path):
        mgr, *_ = _env(tmp_path)
        tool = SkillTool(mgr)
        r = await tool.run(ToolContext(cwd=tmp_path), name="nope")
        assert r.is_error
