"""Phase 13 T2：enter/exit/remove 工具 + isolation 角色 + finalize。"""

from __future__ import annotations

import pytest
from pathlib import Path

from mewcode.config import Config
from mewcode.conversation import Conversation
from mewcode.permission.rules import RuleSet
from mewcode.providers.base import Done, Provider, TextDelta
from mewcode.subagent.manager import BackgroundManager
from mewcode.subagent.model import AgentRole
from mewcode.subagent.runner import RunnerDeps, launch_role, run_once
from mewcode.tools.base import Tool, ToolContext, ToolResult
from mewcode.tools.registry import ToolRegistry
from mewcode.worktree import git as wtgit
from mewcode.worktree.manager import BASE_DIR, WorktreeCfg, WorktreeManager
from mewcode.worktree.tool import (
    WorktreeEnterTool,
    WorktreeExitTool,
    WorktreeRemoveTool,
)

pytestmark = pytest.mark.asyncio


class FakeGit:
    def __init__(self, dirty=False, ahead=0):
        self.dirty = dirty
        self.ahead = ahead
        self.calls = []

    async def __call__(self, cwd, *args):
        self.calls.append(args)
        if args[:1] == ("status",):
            return 0, " M f" if self.dirty else "", ""
        if args[:1] == ("rev-list",):
            return 0, str(self.ahead), ""
        if args[:2] == ("rev-parse", "--abbrev-ref"):
            return 0, "main", ""
        return 0, "", ""


@pytest.fixture
def env(tmp_path, monkeypatch):
    fg = FakeGit()
    monkeypatch.setattr(wtgit, "_git", fg)
    mgr = WorktreeManager(tmp_path, WorktreeCfg())
    ctx = ToolContext(cwd=tmp_path)
    return mgr, ctx, fg


class TestEnterExit:
    async def test_enter_switches_cwd(self, env, tmp_path):
        mgr, ctx, _ = env
        enter = WorktreeEnterTool(mgr)
        r = await enter.run(ctx, "feat/x")
        assert not r.is_error
        assert ctx.cwd == tmp_path / BASE_DIR / "feat+x"
        assert ctx.worktree == ctx.cwd
        assert ctx.worktree_root == tmp_path

    async def test_exit_restores(self, env, tmp_path):
        mgr, ctx, _ = env
        await WorktreeEnterTool(mgr).run(ctx, "w1")
        r = await WorktreeExitTool(mgr).run(ctx)
        assert not r.is_error
        assert ctx.cwd == tmp_path and ctx.worktree is None

    async def test_nested_enter_rejected(self, env):
        mgr, ctx, _ = env
        enter = WorktreeEnterTool(mgr)
        await enter.run(ctx, "w1")
        r = await enter.run(ctx, "w2")
        assert r.is_error and "先 worktree_exit" in r.content

    async def test_exit_without_enter(self, env):
        mgr, ctx, _ = env
        r = await WorktreeExitTool(mgr).run(ctx)
        assert r.is_error and "不在 worktree" in r.content

    async def test_enter_bad_name(self, env):
        mgr, ctx, _ = env
        r = await WorktreeEnterTool(mgr).run(ctx, "../x")
        assert r.is_error

    async def test_session_file_written(self, env, tmp_path):
        mgr, ctx, _ = env
        await WorktreeEnterTool(mgr).run(ctx, "s")
        assert mgr._session_file().read_text() == "s"
        await WorktreeExitTool(mgr).run(ctx)
        assert not mgr._session_file().exists()

    async def test_no_mgr(self, tmp_path):
        ctx = ToolContext(cwd=tmp_path)
        r = await WorktreeEnterTool(None).run(ctx, "x")
        assert r.is_error and "不可用" in r.content


class TestRemove:
    async def test_remove_tool(self, env, tmp_path):
        mgr, ctx, fg = env
        (tmp_path / BASE_DIR / "d").mkdir(parents=True)
        (tmp_path / BASE_DIR / "d" / ".git").write_text("x")
        r = await WorktreeRemoveTool(mgr).run(ctx, "d")
        assert not r.is_error and "已删除" in r.content


def _role(**kw):
    base = dict(
        name="wt-worker", desc="d", source=Path("x.md"), layer="project",
        mtime=0.0, isolation="worktree",
    )
    base.update(kw)
    return AgentRole(**base)


def _deps(tmp_path, mgr, scripts=()):
    cfg = Config(protocol="openai", model="m1", base_url="http://x",
                 api_key="k")
    reg = ToolRegistry()
    reg.register(_T("read_file"))
    conv = Conversation()
    return RunnerDeps(
        registry=reg, config=cfg, provider=FakeProvider(scripts),
        provider_factory=lambda c: FakeProvider(scripts),
        rules=RuleSet(), permission_ask=None, hooks=None,
        emit=lambda s: None,
        parent_ctx=ToolContext(cwd=tmp_path), parent_conv=conv,
        worktree_mgr=mgr,
    )


class FakeProvider(Provider):
    def __init__(self, scripts=()):
        self.scripts = list(scripts)

    async def stream(self, messages, *, system=None, tools=None):
        for ev in self.scripts.pop(0) if self.scripts else [
            TextDelta("done"), Done("x", None)
        ]:
            yield ev


class _T(Tool):
    def __init__(self, name):
        self.name = name

    async def run(self, ctx, **kw):
        return ToolResult("ok")


class TestIsolationRole:
    async def test_launch_in_worktree(self, env, tmp_path):
        """isolation: worktree → ctx.cwd 指向 agent-a<7hex> 目录。"""
        mgr, _, _ = env
        deps = _deps(tmp_path, mgr)
        h = await launch_role(_role(), "任务", deps)
        assert h.worktree is not None
        assert h.worktree.parent == tmp_path / BASE_DIR
        assert h.worktree.name.startswith("agent-a")
        assert h.ctx.cwd == h.worktree
        # isolation 说明注入 system
        assert any(
            "隔离" in b.text or "worktree" in b.text for b in h.system
        )

    async def test_no_mgr_error(self, tmp_path):
        deps = _deps(tmp_path, mgr=None)
        with pytest.raises(ValueError, match="worktree 不可用"):
            await launch_role(_role(), "x", deps)

    async def test_finalize_clean_removes(self, env, tmp_path):
        """干净完成 → finalize 删目录+分支。"""
        mgr, _, fg = env
        deps = _deps(tmp_path, mgr)
        h = await launch_role(_role(), "x", deps)
        h.worktree.mkdir(parents=True, exist_ok=True)  # fake git 不建目录
        (h.worktree / ".git").write_text("x")
        note = await mgr.finalize(h.worktree)
        assert "已清理" in note
        assert any(c[:2] == ("worktree", "remove") for c in fg.calls)

    async def test_finalize_dirty_keeps(self, tmp_path, monkeypatch):
        fg = FakeGit(dirty=True)
        monkeypatch.setattr(wtgit, "_git", fg)
        mgr = WorktreeManager(tmp_path, WorktreeCfg())
        deps = _deps(tmp_path, mgr)
        h = await launch_role(_role(), "x", deps)
        h.worktree.mkdir(parents=True, exist_ok=True)
        note = await mgr.finalize(h.worktree)
        assert "保留" in note and str(h.worktree) in note

    async def test_completed_task_appends_finalize_note(self, tmp_path, monkeypatch):
        """后台任务完成后 finalize 结果进 result。"""
        fg = FakeGit()
        monkeypatch.setattr(wtgit, "_git", fg)
        mgr = WorktreeManager(tmp_path, WorktreeCfg())
        deps = _deps(tmp_path, mgr)
        h = await launch_role(_role(), "x", deps)
        h.worktree.mkdir(parents=True, exist_ok=True)
        (h.worktree / ".git").write_text("x")
        bm = BackgroundManager()
        info = bm.spawn(h, "role", "x")
        await info.task
        assert info.status == "done"
        assert "已清理" in info.result


@pytest.mark.parametrize("before_start", [True, False])
async def test_cancelled_subagent_preserves_dirty_worktree(env, tmp_path, before_start):
    import asyncio

    manager, _, git = env
    git.dirty = True
    deps = _deps(tmp_path, manager)
    started = asyncio.Event()

    async def stream(*args, **kwargs):
        started.set()
        await asyncio.Future()
        yield Done("x", {})

    deps.provider.stream = stream
    handle = await launch_role(_role(), "x", deps)
    handle.worktree.mkdir(parents=True)
    draft = handle.worktree / "draft"
    draft.write_text("unfinished")
    background = BackgroundManager()
    info = background.spawn(handle, "role", "x")
    if not before_start:
        await started.wait()
    await background.cancel_all()
    assert info.status == "cancelled" and str(handle.worktree) in background.notices[0]
    assert draft.read_text() == "unfinished"
    assert not any(c[:2] == ("worktree", "remove") for c in git.calls)


async def test_finalize_keeps_worktree_when_git_status_fails(tmp_path, monkeypatch):
    async def git(cwd, *args):
        assert args[0] == "status"
        return 1, "", "status unavailable"

    monkeypatch.setattr(wtgit, "_git", git)
    note = await WorktreeManager(tmp_path).finalize(tmp_path / "draft")
    assert "保留" in note and "draft" in note
