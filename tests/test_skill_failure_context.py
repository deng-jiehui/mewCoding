"""诊断准备：候选环境、有限配置与脱敏结果必须保留来源边界。"""

from html import unescape
import json
from pathlib import Path
import runpy
import subprocess
import sys

from mewcode.config import Config
from mewcode.conversation import Conversation
from mewcode.permission.engine import PermissionEngine
from mewcode.skills import scan_layers
from mewcode.skills.manager import SkillManager
from mewcode.skills.tool import SkillTool
from mewcode.sysprompt.reminders import SkillReminder
from mewcode.tools import ToolContext, default_registry


BUILTIN = Path(__file__).resolve().parents[1] / "src/mewcode/skills/builtin"
SCRIPT = BUILTIN / "failure-triage/scripts/prepare_context.py"


def collector():
    assert SCRIPT.is_file(), "T2.2 尚未提供诊断事实采集脚本"
    return runpy.run_path(str(SCRIPT))


def repository(path):
    subprocess.run(
        ["git", "-C", str(path), "init", "-q"], check=True,
        capture_output=True, timeout=10,
    )


def test_candidates_do_not_run_or_claim_the_actual_interpreter(
    tmp_path, monkeypatch,
):
    module = collector()
    local = tmp_path / ".venv/Scripts/python.exe"
    local.parent.mkdir(parents=True)
    local.write_text("not executable", encoding="utf-8")
    other = tmp_path / "other-python.exe"
    other.write_text("not executable", encoding="utf-8")
    monkeypatch.setattr(
        module["shutil"], "which",
        lambda name: str(other) if name == "python" else None,
    )
    original = subprocess.run

    def only_git(arguments, **kwargs):
        assert arguments[0] == "git", "准备不能执行候选解释器"
        return original(arguments, **kwargs)

    monkeypatch.setattr(subprocess, "run", only_git)
    data = module["collect_context"](tmp_path)
    candidates = data["interpreters"]["candidates"]
    assert {entry["path"] for entry in candidates} == {str(local), str(other)}
    assert {entry["source"] for entry in candidates} == {"project", "PATH"}
    assert data["interpreters"]["actual"] is None
    assert data["interpreters"]["status"] == "unverified"
    assert "version" not in json.dumps(data)
    assert data["failure_context"]["status"] == "not_provided"


def test_project_subdirectory_finds_own_configs_and_virtualenv(tmp_path):
    repository(tmp_path)
    (tmp_path / "pyproject.toml").write_text(
        "invalid TOML SECRET", encoding="utf-8",
    )
    (tmp_path / "requirements.txt").write_text(
        "credential=SECRET", encoding="utf-8",
    )
    executable = tmp_path / ".venv/bin/python"
    executable.parent.mkdir(parents=True)
    executable.touch()
    task = tmp_path / "apps/web"
    task.mkdir(parents=True)
    (task / "package.json").write_text("invalid JSON SECRET", encoding="utf-8")
    data = collector()["collect_context"](task)
    assert data["repository"]["root_is_execution_directory"] is False
    assert data["repository"]["root"] == str(tmp_path.resolve())
    assert data["configs"]["relative_to"] == "repository_root"
    assert set(data["configs"]["paths"]) == {
        "apps/web/package.json", "pyproject.toml", "requirements.txt",
    }
    assert str(executable) in {
        entry["path"] for entry in data["interpreters"]["candidates"]
    }
    assert "SECRET" not in json.dumps(data)


def test_no_config_does_not_mean_missing_dependencies(tmp_path):
    data = collector()["collect_context"](tmp_path)
    assert data["configs"]["status"] == "not_found"
    assert data["configs"]["paths"] == []
    assert data["interpreters"]["actual"] is None
    assert "not_installed" not in json.dumps(data)


def test_non_repository_does_not_collect_unrelated_parent_config(tmp_path):
    (tmp_path / "requirements.txt").write_text("outer", encoding="utf-8")
    task = tmp_path / "plain"
    task.mkdir()
    data = collector()["collect_context"](task)
    assert data["configs"]["paths"] == []
    assert data["repository"]["status"] == "not_repository"


def test_proxies_report_flags_without_credentials_or_other_environment(
    tmp_path, monkeypatch,
):
    module = collector()
    for name in (
        "http_proxy", "https_proxy", "all_proxy", "no_proxy",
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(
        "HTTPS_PROXY", "http://private-user:private-pass@secret-host:8080",
    )
    monkeypatch.setenv("NO_PROXY", "internal-host,private-domain")
    monkeypatch.setenv("UNRELATED_SECRET", "private-token")
    data = module["collect_context"](tmp_path)
    assert data["proxy"]["configured"] == {
        "http": False, "https": True, "all": False, "no_proxy": True,
    }
    rendered = json.dumps(data)
    for secret in (
        "private-user", "private-pass", "secret-host", "internal-host",
        "private-domain", "private-token", "UNRELATED_SECRET",
    ):
        assert secret not in rendered


def test_collection_limits_mark_omissions(tmp_path):
    module = collector()
    for name in module["CONFIG_NAMES"]:
        (tmp_path / name).touch()
    data = module["collect_context"](tmp_path)
    assert len(data["configs"]["paths"]) == module["MAX_CONFIGS"]
    assert data["configs"]["truncated"] is True


def test_collection_failures_preserve_available_facts(tmp_path, monkeypatch):
    module = collector()
    (tmp_path / "requirements.txt").touch()

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("git", 2)

    monkeypatch.setattr(subprocess, "run", timeout)
    data = module["collect_context"](tmp_path)
    assert data["repository"]["status"] == "unavailable"
    assert data["configs"]["paths"] == ["requirements.txt"]
    assert data["errors"]


def test_inaccessible_config_is_not_reported_as_absent(tmp_path, monkeypatch):
    module = collector()
    original = Path.is_file

    def inaccessible(path):
        if path.name == "pyproject.toml":
            raise PermissionError("do not leak private-error")
        return original(path)

    monkeypatch.setattr(Path, "is_file", inaccessible)
    data = module["collect_context"](tmp_path)
    assert data["configs"]["status"] == "unavailable"
    assert data["errors"]
    assert "private-error" not in json.dumps(data)


def test_cli_honors_task_directory_without_writing_files(tmp_path):
    assert SCRIPT.is_file(), "T2.2 尚未提供诊断事实采集脚本"
    (tmp_path / "go.mod").write_text("module demo", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-X", "utf8", str(SCRIPT), "--cwd", str(tmp_path)],
        capture_output=True, text=True, encoding="utf-8", check=True,
        timeout=10,
    )
    data = json.loads(result.stdout)
    assert data["configs"]["paths"] == ["go.mod"]
    assert not result.stderr
    assert {path.name for path in tmp_path.iterdir()} == {"go.mod"}


class CommandAudit:
    def __init__(self):
        self.commands = []

    async def tool_pre(self, name, arguments, rule_arg):
        if name == "run_command":
            self.commands.append(arguments["command"])
        return None

    async def fire(self, *args):
        pass


def manager_environment(tmp_path, mode="permissive"):
    def no_provider(config):
        raise AssertionError("T2.2 不应创建 Provider")

    registry = default_registry()
    known = {spec.name for spec in registry.specs()}
    index, errors = scan_layers([("builtin", BUILTIN)], known)
    assert not errors
    config = Config(
        protocol="openai", model="local", base_url="unused", api_key="unused",
    )
    manager = SkillManager(
        registry, config, no_provider, Conversation(), index, [], known,
    )
    registry.register(SkillTool(manager))
    audit = CommandAudit()
    ctx = ToolContext(
        cwd=tmp_path, hooks=audit,
        permission=PermissionEngine(tmp_path, mode=mode),
    )
    return manager, registry, ctx, audit


async def test_activation_reuses_snapshot_until_reactivation(
    tmp_path,
):
    (tmp_path / "requirements.txt").touch()
    manager, registry, ctx, audit = manager_environment(tmp_path)
    assert not audit.commands
    assert (
        manager.index["failure-triage"].prepare == "scripts/prepare_context.py"
    )
    result = await registry.execute(ctx, "skill", {"name": "failure-triage"})
    assert not result.is_error
    assert '<skill-context status="available"' in result.content
    assert "requirements.txt" in unescape(result.content)
    assert len(audit.commands) == 1
    reminder = SkillReminder(manager)
    first = reminder.reminder_for(1)
    (tmp_path / "go.mod").touch()
    assert reminder.reminder_for(2) == first
    assert len(audit.commands) == 1
    await registry.execute(ctx, "skill", {"name": "failure-triage"})
    assert len(audit.commands) == 1
    assert reminder.reminder_for(3) == first
    await registry.execute(ctx, "skill", {
        "name": "failure-triage", "refresh": True,
    })
    assert len(audit.commands) == 2
    assert "go.mod" in manager.rendered_sops()
    manager.clear_active()
    assert reminder.reminder_for(3) is None


async def test_denied_preparation_keeps_static_instructions(tmp_path):
    manager, _, ctx, audit = manager_environment(tmp_path, mode="strict")
    skill, _ = await manager.activate("failure-triage", ctx=ctx)
    rendered = skill.render("只分析，不修改")
    assert '<skill-context status="unavailable"' in rendered
    assert "权限拒绝" in rendered
    assert "只分析，不修改" in rendered
    assert "基于事实的失败归因" in rendered
    assert len(audit.commands) == 1
