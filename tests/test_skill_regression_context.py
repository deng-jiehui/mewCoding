"""修复 Skill 的轻量项目事实采集：真实临时仓库与失败降级。"""

import json
from pathlib import Path
import runpy
import subprocess
import sys

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "src/mewcode/skills/builtin/regression-fix/scripts/prepare_context.py"
)


def collector():
    assert SCRIPT.is_file(), "T1.2 尚未提供项目事实采集脚本"
    return runpy.run_path(str(SCRIPT))


def git(cwd, *args):
    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True,
        capture_output=True, timeout=10,
    )


def repository(tmp_path):
    root = tmp_path / "项目 repo"
    root.mkdir()
    git(root, "init", "-q")
    return root


def test_non_git_config_locations_without_inferred_environment(tmp_path):
    (tmp_path / "package.json").write_text("not JSON", encoding="utf-8")
    data = collector()["collect_context"](tmp_path)
    assert data["repository"]["status"] == "not_repository"
    assert data["configs"]["paths"] == ["package.json"]
    assert data["configs"]["relative_to"] == "execution_directory"
    assert data["captured_at"]
    excluded = {"cwd", "python", "platform", "test_command", "reproduction"}
    assert not excluded & data.keys()
    assert not data["errors"]


def test_nested_project_uses_repository_root_and_nearby_configs(tmp_path):
    root = repository(tmp_path)
    (root / "pyproject.toml").write_text("[project]", encoding="utf-8")
    sub = root / "apps" / "web"
    sub.mkdir(parents=True)
    (sub / "package.json").write_text("{}", encoding="utf-8")
    (root / "elsewhere").mkdir()
    (root / "elsewhere" / "go.mod").write_text("module hidden")
    data = collector()["collect_context"](sub)
    assert Path(data["repository"]["root"]) == root.resolve()
    assert data["configs"]["paths"] == [
        "apps/web/package.json", "pyproject.toml",
    ]
    assert data["configs"]["relative_to"] == "repository_root"
    assert data["configs"]["truncated"] is False


def test_git_changes_preserve_status_and_unicode_filenames(tmp_path):
    root = repository(tmp_path)
    path = root / "参数 & name.py"
    path.write_text("old", encoding="utf-8")
    git(root, "add", "--", path.name)
    path.write_text("new", encoding="utf-8")
    (root / "untracked.txt").write_text("new", encoding="utf-8")
    data = collector()["collect_context"](root)
    entries = {
        item["path"]: item["status"] for item in data["changes"]["entries"]
    }
    assert entries[path.name] == "AM"
    assert entries["untracked.txt"] == "??"
    assert "root" not in data["repository"]


def test_git_rename_retains_both_paths(tmp_path):
    root = repository(tmp_path)
    (root / "old name.txt").write_text("content", encoding="utf-8")
    git(root, "add", ".")
    git(
        root, "-c", "user.name=Local",
        "-c", "user.email=local@example.invalid",
        "-c", "commit.gpgsign=false", "-c", "core.hooksPath=disabled-hooks",
        "commit", "-qm", "local baseline",
    )
    git(root, "mv", "old name.txt", "new name.txt")
    data = collector()["collect_context"](root)
    assert data["changes"]["entries"] == [
        {"status": "R ", "path": "new name.txt",
         "previous_path": "old name.txt"},
    ]


def test_linked_worktree_is_collected_instead_of_main_checkout(tmp_path):
    root = repository(tmp_path)
    (root / "go.mod").write_text("module demo")
    git(root, "add", ".")
    git(
        root, "-c", "user.name=Local",
        "-c", "user.email=local@example.invalid",
        "-c", "commit.gpgsign=false", "-c", "core.hooksPath=disabled-hooks",
        "commit", "-qm", "local baseline",
    )
    worktree = tmp_path / "独立 worktree"
    git(root, "worktree", "add", "--detach", str(worktree))
    (root / "main-only.txt").touch()
    (worktree / "worktree-only.txt").touch()
    sub = worktree / "module"
    sub.mkdir()
    data = collector()["collect_context"](sub)
    assert Path(data["repository"]["root"]) == worktree.resolve()
    paths = [entry["path"] for entry in data["changes"]["entries"]]
    assert "worktree-only.txt" in paths and "main-only.txt" not in paths


def test_changed_file_list_is_bounded_and_marks_omissions(tmp_path):
    root = repository(tmp_path)
    module = collector()
    for index in range(module["MAX_CHANGES"] + 3):
        (root / f"file-{index:03}.txt").touch()
    data = module["collect_context"](root)
    assert len(data["changes"]["entries"]) == module["MAX_CHANGES"]
    assert data["changes"]["truncated"] is True


def test_configuration_search_does_not_leave_non_git_directory(tmp_path):
    (tmp_path / "go.mod").write_text("module outer")
    sub = tmp_path / "plain"
    sub.mkdir()
    data = collector()["collect_context"](sub)
    assert data["configs"]["paths"] == []


def test_git_unavailable_is_not_reported_as_non_repository(
    tmp_path, monkeypatch,
):
    module = collector()

    def unavailable(*args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(subprocess, "run", unavailable)
    data = module["collect_context"](tmp_path)
    assert data["repository"]["status"] == "unavailable"
    assert data["errors"]


def test_git_timeout_preserves_available_configuration(tmp_path, monkeypatch):
    module = collector()
    (tmp_path / "go.mod").write_text("module demo")

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("git", 2)

    monkeypatch.setattr(subprocess, "run", timeout)
    data = module["collect_context"](tmp_path)
    assert data["repository"]["status"] == "unavailable"
    assert data["configs"]["paths"] == ["go.mod"]
    assert data["errors"]


def test_configuration_permission_error_is_not_reported_as_absence(
    tmp_path, monkeypatch,
):
    module = collector()
    (tmp_path / "pyproject.toml").touch()
    original = Path.is_file

    def denied(path):
        if path.name == "pyproject.toml":
            raise PermissionError("no access")
        return original(path)

    monkeypatch.setattr(Path, "is_file", denied)
    data = module["collect_context"](tmp_path)
    assert data["configs"]["paths"] == []
    assert any(error["stage"] == "configs" for error in data["errors"])


def test_cli_uses_explicit_task_directory(tmp_path):
    assert SCRIPT.is_file(), "T1.2 尚未提供项目事实采集脚本"
    (tmp_path / "Cargo.toml").write_text("[package]")
    result = subprocess.run(
        [sys.executable, "-X", "utf8", str(SCRIPT), "--cwd", str(tmp_path)],
        capture_output=True, text=True, encoding="utf-8", check=True,
        timeout=10,
    )
    data = json.loads(result.stdout)
    assert data["configs"]["paths"] == ["Cargo.toml"]
    assert result.stderr == ""
