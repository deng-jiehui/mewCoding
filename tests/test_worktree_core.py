"""Phase 13 T1：名校验 + git 封装 + WorktreeManager 生命周期。"""

from __future__ import annotations

import os
import pytest
from pathlib import Path

from mewcode.worktree import git as wtgit
from mewcode.worktree.manager import BASE_DIR, WorktreeCfg, WorktreeManager
from mewcode.worktree.names import agent_name, validate_name

pytestmark = pytest.mark.asyncio


class TestDirtyFilter:
    """link_dirs 软链的 ?? 行不算 dirty（Windows junction 无尾斜杠坑）。"""

    async def test_linked_dir_exempt(self, tmp_path, monkeypatch):
        class FG:
            async def __call__(self, cwd, *a):
                if a[:1] == ("status",):
                    return 0, "?? node_modules\n?? .env\n", ""
                return 0, "", ""
        monkeypatch.setattr(wtgit, "_git", FG())
        mgr = WorktreeManager(
            tmp_path, WorktreeCfg(link_dirs=("node_modules", ".env")))
        assert not await mgr._is_dirty(tmp_path)

    async def test_real_change_still_dirty(self, tmp_path, monkeypatch):
        class FG:
            async def __call__(self, cwd, *a):
                if a[:1] == ("status",):
                    return 0, "?? node_modules\n M src/a.py\n", ""
                return 0, "", ""
        monkeypatch.setattr(wtgit, "_git", FG())
        mgr = WorktreeManager(
            tmp_path, WorktreeCfg(link_dirs=("node_modules",)))
        assert await mgr._is_dirty(tmp_path)

    async def test_nested_link_dir(self, tmp_path, monkeypatch):
        class FG:
            async def __call__(self, cwd, *a):
                if a[:1] == ("status",):
                    return 0, "?? frontend/node_modules\n", ""
                return 0, "", ""
        monkeypatch.setattr(wtgit, "_git", FG())
        mgr = WorktreeManager(
            tmp_path, WorktreeCfg(link_dirs=("frontend/node_modules",)))
        assert not await mgr._is_dirty(tmp_path)


def _mk_wt(root: Path, slug: str, age_s: float = 0) -> Path:
    """造一个伪 worktree：目录 + .git 指针文件。"""
    wt = root / BASE_DIR / slug
    wt.mkdir(parents=True, exist_ok=True)
    (wt / ".git").write_text("gitdir: /x", encoding="utf-8")
    if age_s:
        old = wt.stat().st_mtime - age_s
        os.utime(wt, (old, old))
    return wt


class FakeGit:
    """按 argv 分派的 git 替身；calls 记录调用用于断言。"""

    def __init__(self, dirty=False, ahead=0, fail=False):
        self.dirty = dirty
        self.ahead = ahead
        self.fail = fail
        self.calls: list[tuple] = []

    async def __call__(self, cwd, *args):
        self.calls.append(args)
        if self.fail:
            return 1, "", "git 错误"
        if args[:1] == ("status",):
            return 0, " M x" if self.dirty else "", ""
        if args[:1] == ("rev-list",):
            return 0, str(self.ahead), ""
        if args[:2] == ("rev-parse", "--abbrev-ref"):
            return 0, "main", ""
        if args[:2] == ("rev-parse", "--verify"):
            return 0, "a" * 40, ""
        if args[:1] == ("config",) and args[1] == "core.hooksPath":
            return 0, "", ""
        return 0, "", ""


@pytest.fixture
def mgr(tmp_path, monkeypatch):
    fg = FakeGit()
    monkeypatch.setattr(wtgit, "_git", fg)
    m = WorktreeManager(tmp_path, WorktreeCfg())
    return m, fg


class TestValidateName:
    @pytest.mark.parametrize("name,slug", [
        ("fix-bug", "fix-bug"),
        ("team/alice", "team+alice"),       # 嵌套扁平化
        ("a.b_c", "a.b_c"),
    ])
    async def test_ok(self, name, slug):
        flat, err = validate_name(name)
        assert flat == slug and err == ""

    @pytest.mark.parametrize("name", [
        "", "../etc", "a/../b", "a//b", "a/", "/a", "-x",
        "x" * 70, "名 字", "a b",
    ])
    async def test_bad(self, name):
        flat, err = validate_name(name)
        assert flat is None and err

    async def test_agent_name_shape(self):
        assert agent_name("ABCDEF12345") == "agent-aabcdef1"


class TestEnsure:
    async def test_fast_recovery_zero_git(self, mgr, tmp_path):
        """目录+ .git 在 → 直返，一次 git 都不调。"""
        _mk_wt(tmp_path, "exist")
        m, fg = mgr
        wt, err = await m.ensure("exist")
        assert wt is not None and err == ""
        assert fg.calls == []

    async def test_create_runs_add_B(self, mgr, tmp_path):
        m, fg = mgr
        wt, err = await m.ensure("new/one")
        assert err == "" and wt == tmp_path / BASE_DIR / "new+one"
        add = [c for c in fg.calls if c[:2] == ("worktree", "add")]
        assert add and add[0][2] == "-B" and add[0][3] == "wt/new+one"

    async def test_create_failure(self, tmp_path, monkeypatch):
        fg = FakeGit(fail=True)
        monkeypatch.setattr(wtgit, "_git", fg)
        m = WorktreeManager(tmp_path, WorktreeCfg())
        wt, err = await m.ensure("x")
        assert wt is None and "创建失败" in err

    async def test_bad_name_no_git(self, mgr):
        m, fg = mgr
        wt, err = await m.ensure("../evil")
        assert wt is None and err and fg.calls == []

    async def test_exclude_written(self, mgr, tmp_path):
        m, _ = mgr
        await m.ensure("x")
        ex = tmp_path / ".git" / "info" / "exclude"
        assert ".mewcode/worktrees/" in ex.read_text()


class TestRemove:
    async def test_dirty_refused(self, tmp_path, monkeypatch):
        fg = FakeGit(dirty=True)
        monkeypatch.setattr(wtgit, "_git", fg)
        m = WorktreeManager(tmp_path, WorktreeCfg())
        _mk_wt(tmp_path, "d")
        msg = await m.remove("d")
        assert "拒绝删除" in msg and "未提交" in msg

    async def test_unmerged_refused(self, tmp_path, monkeypatch):
        fg = FakeGit(ahead=3)
        monkeypatch.setattr(wtgit, "_git", fg)
        m = WorktreeManager(tmp_path, WorktreeCfg())
        _mk_wt(tmp_path, "u")
        msg = await m.remove("u")
        assert "未合并" in msg and "3" in msg

    async def test_clean_removed(self, mgr, tmp_path):
        m, fg = mgr
        _mk_wt(tmp_path, "c")
        msg = await m.remove("c")
        assert "已删除" in msg
        assert any(c[:2] == ("worktree", "remove") for c in fg.calls)
        assert any(c[:2] == ("branch", "-D") for c in fg.calls)

    async def test_force_overrides(self, tmp_path, monkeypatch):
        fg = FakeGit(dirty=True, ahead=5)
        monkeypatch.setattr(wtgit, "_git", fg)
        m = WorktreeManager(tmp_path, WorktreeCfg())
        _mk_wt(tmp_path, "f")
        msg = await m.remove("f", force=True)
        assert "已删除" in msg


class TestSweep:
    async def test_agent_dirs_removed_manual_untouched(
        self, tmp_path, monkeypatch
    ):
        fg = FakeGit()
        monkeypatch.setattr(wtgit, "_git", fg)
        m = WorktreeManager(
            tmp_path, WorktreeCfg(max_age_hours=1)
        )
        _mk_wt(tmp_path, "agent-a1b2c3d4", age_s=7200)  # 超龄自动目录 → 删
        _mk_wt(tmp_path, "my-manual", age_s=7200)       # 手动目录 → 不碰
        _mk_wt(tmp_path, "agent-a4e5f6a1", age_s=0)     # 没超龄 → 不碰
        n = await m.sweep()
        assert n == 1
        removed = [
            c for c in fg.calls if c[:2] == ("worktree", "remove")
        ]
        assert len(removed) == 1 and "agent-a1b2c3d4" in removed[0][-1]

    async def test_session_active_skipped(self, tmp_path, monkeypatch):
        fg = FakeGit()
        monkeypatch.setattr(wtgit, "_git", fg)
        m = WorktreeManager(tmp_path, WorktreeCfg(max_age_hours=1))
        _mk_wt(tmp_path, "agent-a11223a4", age_s=7200)
        m.write_session("agent-a11223a4")
        n = await m.sweep()
        assert n == 0


class TestSession:
    async def test_roundtrip(self, tmp_path):
        m = WorktreeManager(tmp_path, WorktreeCfg())
        _mk_wt(tmp_path, "s1")
        m.write_session("s1")
        assert m.read_session() == tmp_path / BASE_DIR / "s1"
        m.write_session(None)
        assert m.read_session() is None

    async def test_stale_dir_cleared(self, tmp_path):
        m = WorktreeManager(tmp_path, WorktreeCfg())
        m.write_session("ghost")
        assert m.read_session() is None
        assert not m._session_file().exists()  # 失效自动清空
