"""用真实仓库验证收尾不会删除尚未接收的子任务成果。"""

import os
import subprocess

import pytest

from mewcode.worktree import git as wtgit
from mewcode.worktree.manager import WorktreeCfg, WorktreeManager


def git(cwd, *args):
    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True,
        capture_output=True, text=True, encoding="utf-8", timeout=10,
    ).stdout.strip()


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "项目"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "测试")
    git(root, "config", "user.email", "test@example.invalid")
    git(root, "config", "commit.gpgsign", "false")
    git(root, "commit", "--allow-empty", "-m", "初始提交")
    return WorktreeManager(root, WorktreeCfg(max_age_hours=1))


async def committed_worktree(manager):
    wt, error = await manager.ensure("agent-a1234567")
    assert not error
    (wt / "result.txt").write_text("子任务成果\n", encoding="utf-8")
    git(wt, "add", "result.txt")
    git(wt, "commit", "-m", "完成子任务")
    return wt


@pytest.mark.parametrize("detached", [False, True])
@pytest.mark.parametrize("action", ["finalize", "remove", "sweep"])
async def test_cleanup_preserves_unmerged_commit(repository, detached, action):
    wt = await committed_worktree(repository)
    commit = git(wt, "rev-parse", "HEAD")
    if detached:
        git(repository.root, "checkout", "--detach")

    if action == "remove":
        note = await repository.remove(wt.name)
        assert "拒绝删除" in note
    elif action == "sweep":
        os.utime(wt, (0, 0))
        assert await repository.sweep() == 0
    else:
        note = await repository.finalize(wt)
        assert "未合并" in note
        assert str(wt) in note
        assert "wt/agent-a1234567" in note

    assert wt.is_dir()
    assert git(repository.root, "rev-parse", "wt/agent-a1234567") == commit


async def test_finalize_removes_merged_worktree(repository):
    wt = await committed_worktree(repository)
    git(repository.root, "merge", "--ff-only", "wt/agent-a1234567")

    note = await repository.finalize(wt)

    assert not wt.exists()
    assert git(repository.root, "branch", "--list", "wt/agent-a1234567") == ""
    assert (repository.root / "result.txt").read_text(encoding="utf-8") == (
        "子任务成果\n"
    )
    assert "已清理" in note


@pytest.mark.parametrize("action", ["finalize", "remove", "sweep"])
@pytest.mark.parametrize("failure", ["status", "rev-parse", "rev-list"])
async def test_cleanup_preserves_when_git_check_fails(
    repository, monkeypatch, action, failure,
):
    wt, error = await repository.ensure("agent-a1234567")
    assert not error
    os.utime(wt, (0, 0))
    original = wtgit._git

    async def failing_git(cwd, *args):
        if args[0] == failure:
            return 1, "", "模拟查询失败"
        return await original(cwd, *args)

    monkeypatch.setattr(wtgit, "_git", failing_git)
    if action == "remove":
        result = await repository.remove(wt.name)
        assert "拒绝删除" in result
    elif action == "sweep":
        assert await repository.sweep() == 0
    else:
        result = await repository.finalize(wt)
        assert "保留" in result
    assert wt.is_dir()
    assert git(repository.root, "branch", "--list", "wt/agent-a1234567")


async def test_finalize_keeps_branch_when_directory_removal_fails(
    repository, monkeypatch,
):
    wt, error = await repository.ensure("agent-a1234567")
    assert not error
    original = wtgit._git

    async def failing_git(cwd, *args):
        if args[:2] == ("worktree", "remove"):
            return 1, "", "模拟目录占用"
        return await original(cwd, *args)

    monkeypatch.setattr(wtgit, "_git", failing_git)
    result = await repository.finalize(wt)

    assert wt.is_dir()
    assert git(repository.root, "branch", "--list", "wt/agent-a1234567")
    assert "清理失败" in result
    assert "已清理" not in result
