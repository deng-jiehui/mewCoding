"""完整修复案例：本地预设模型响应，实际工具、证据和会话存档。"""

from html import unescape
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

from mewcode.agent.events import AgentDone, StateWarning, ToolCallEnd
from mewcode.agent.loop import AgentLoop
from mewcode.config import Config
from mewcode.context.runtime import StateTracker
from mewcode.conversation import Conversation
from mewcode.memory.session import SessionStore
from mewcode.permission.engine import PermissionEngine
from mewcode.providers.base import (
    Done, Provider, ReminderBlock, TextDelta, ToolCallDone, ToolResultBlock,
)
from mewcode.skills.loader import scan_layers
from mewcode.skills.manager import SkillManager
from mewcode.skills.tool import SkillTool
from mewcode.sysprompt.reminders import SkillReminder
from mewcode.tools.base import ToolContext
from mewcode.tools.command import RunCommandTool
from mewcode.tools.file_tools import EditFileTool, ReadFileTool
from mewcode.tools.registry import ToolRegistry


PROJECT = Path(__file__).resolve().parents[1]
SKILL = PROJECT / "src/mewcode/skills/builtin/regression-fix"
FIXTURE = PROJECT / "tests/fixtures/skills/regression_fix"
CHECK_COMMAND = (
    f'"{sys.executable}" -B -X utf8 -m unittest discover '
    "-s . -p check_request_options.py -v"
)
OLD = '    request_timeout = options.pop("request_timeout", 30)'
NEW = (
    '    if "timeout" in options:\n'
    '        if "request_timeout" in options:\n'
    '            raise TypeError("不能同时传入 timeout 和 request_timeout")\n'
    '        options["request_timeout"] = options.pop("timeout")\n' + OLD
)


def blocks(messages, block_type):
    return [
        block for message in messages if isinstance(message.content, list)
        for block in message.content if isinstance(block, block_type)
    ]


class LocalRepairProvider(Provider):
    """预设动作只驱动接线；从实际回灌读取路径、检查结果及证据 ID。"""

    def __init__(self):
        self.rounds = 0
        self.prepared = None
        self.resource_root = None
        self.report = ""
        self.reminders = []

    def next_response(self, messages):
        results = {
            b.tool_use_id: b for b in blocks(messages, ToolResultBlock)
        }
        if not results:
            return ToolCallDone("activate", "skill", {
                "name": "regression-fix", "args": "修复旧参数别名并保留原约定",
            })

        reminders = blocks(messages, ReminderBlock)
        assert len(reminders) == 1
        self.reminders.append(reminders[0].text)
        activated = results["activate"]
        assert not activated.is_error
        if self.resource_root is None:
            root = re.search(r"^Skill 资源根目录：(.+)$", activated.content, re.M)
            assert root is not None
            self.resource_root = Path(root[1])
            context = re.search(
                r'<skill-context status="(\w+)"[^>]*>(.*?)</skill-context>',
                activated.content, re.S,
            )
            assert context is not None
            self.prepared = context[1] == "available"
            if self.prepared:
                output = unescape(context[2]).split("stdout:\n", 1)[1]
                facts, _ = json.JSONDecoder().raw_decode(output)
                assert facts["repository"]["root_is_execution_directory"]
                assert "pytest.ini" in facts["configs"]["paths"]
            else:
                assert "准备事实不可用" in context[2]

        assert str(self.resource_root) in reminders[0].text
        assert "<skill-context" in reminders[0].text
        for call_id, result in results.items():
            if result.is_error:
                self.report = (
                    f"限制：{call_id} 未完成：{result.content}\n"
                    f"证据：{result.evidence_id}\n"
                    "未修改产品文件，目标修复及兼容检查尚未验证。"
                )
                return TextDelta(self.report)

        if "index" not in results:
            return ToolCallDone("index", "read_file", {
                "path": str(self.resource_root / "references/index.md"),
            })
        if "reference" not in results:
            target = re.search(r"\]\((compatibility\.md)\)",
                               results["index"].content)
            assert target is not None
            return ToolCallDone("reference", "read_file", {
                "path": str(self.resource_root / "references" / target[1]),
            })
        if "source" not in results:
            return ToolCallDone("source", "read_file", {
                "path": "request_options.py",
            })
        if "checks" not in results:
            return ToolCallDone("checks", "read_file", {
                "path": "check_request_options.py",
            })
        if "before" not in results:
            return ToolCallDone("before", "run_command", {
                "command": CHECK_COMMAND, "timeout": 10,
            })
        before = results["before"]
        assert "FAILED (errors=2)" in before.content
        assert "Ran 6 tests" in before.content
        if "edit" not in results:
            assert OLD in results["source"].content
            return ToolCallDone("edit", "edit_file", {
                "path": "request_options.py",
                "old_string": OLD, "new_string": NEW,
            })
        if "after" not in results:
            return ToolCallDone("after", "run_command", {
                "command": CHECK_COMMAND, "timeout": 10,
            })
        after = results["after"]
        assert "exit code: 0" in after.content
        assert "Ran 6 tests" in after.content and "OK" in after.content
        limitation = (
            "真实模型自主修复效果未评测。" if self.prepared else
            "准备事实不可用，已根据实际源码与命令结果验证；"
            "真实模型自主修复效果未评测。"
        )
        self.report = (
            "原因：旧参数缺少到新参数的映射。\n"
            "修改：仅补齐别名转换及双参数冲突检查，保留未知参数校验。\n"
            "验证：两项目标检查由报错变通过，四项保留行为前后均通过。\n"
            f"修改前证据：{before.evidence_id}\n"
            f"修改后证据：{after.evidence_id}\n限制：{limitation}"
        )
        return TextDelta(self.report)

    async def stream(self, messages, *, system=None, tools=None):
        self.rounds += 1
        response = self.next_response(messages)
        if isinstance(response, ToolCallDone):
            assert response.name in {spec.name for spec in tools}
        yield response
        yield Done("local-scripted", None)


class CommandAudit:
    """观察真实准备执行次数，可通过原 Hook 入口拒绝检查命令。"""

    def __init__(self, block_checks):
        self.block_checks = block_checks
        self.commands = []

    async def tool_pre(self, name, args, rule_arg):
        if name == "run_command":
            self.commands.append(args["command"])
            if self.block_checks and args["command"] == CHECK_COMMAND:
                return "本地案例拒绝执行检查"
        return None

    async def fire(self, event, payload):
        pass


def no_remote_provider(_config):
    raise AssertionError("本地案例禁止创建远程 Provider")


@pytest.mark.parametrize("scenario", [
    "success", "prepare_missing", "reference_missing", "command_denied",
])
async def test_regression_fix_complete_local_flow(tmp_path, scenario):
    task = tmp_path / "缺陷项目"
    task.mkdir()
    for name in ("request_options.py", "check_request_options.py"):
        shutil.copyfile(FIXTURE / name, task / name)
    (task / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (task / ".gitignore").write_text(".mewcode/\n", encoding="utf-8")
    for args in (("init", "-q"), ("add", "."), (
        "-c", "user.name=Local", "-c", "user.email=local@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", "local fixture",
    )):
        subprocess.run(
            ["git", "-C", str(task), *args], check=True,
            capture_output=True, timeout=10,
        )
    installed = tmp_path / "installed-skills" / "regression-fix"
    omitted = {
        "prepare_missing": "prepare_context.py",
        "reference_missing": "compatibility.md",
    }.get(scenario, "unused")
    shutil.copytree(SKILL, installed, ignore=shutil.ignore_patterns(
        omitted, "__pycache__",
    ))
    original_checks = (task / "check_request_options.py").read_bytes()
    original_source = (task / "request_options.py").read_bytes()
    source_fixture = (FIXTURE / "request_options.py").read_bytes()
    session = SessionStore(task)
    conv = Conversation(listener=session)
    session.bind(conv)
    session.new_session(session_id="regression-fix-local")
    conv.add("user", "请修复旧参数调用失败，保留新参数及错误输入行为。")
    registry = ToolRegistry()
    for tool in (ReadFileTool(), EditFileTool(), RunCommandTool()):
        registry.register(tool)
    known = {spec.name for spec in registry.specs()}
    index, errors = scan_layers([
        ("builtin", installed.parent),
    ], known)
    assert not errors
    config = Config(
        protocol="openai", model="local", base_url="unused", api_key="unused",
    )
    manager = SkillManager(
        registry, config, no_remote_provider, conv, index, errors, known,
    )
    registry.register(SkillTool(manager))
    tracker = StateTracker(task, session.session_id, "main")
    audit = CommandAudit(scenario == "command_denied")
    provider = LocalRepairProvider()
    loop = AgentLoop(
        provider, registry, ToolContext(
            cwd=task, hooks=audit,
            permission=PermissionEngine(task, mode="permissive"),
        ),
        reminder=SkillReminder(manager), state_tracker=tracker,
    )
    events = [event async for event in loop.run(
        conv, system=manager.index_text(), tools=registry.specs(),
    )]
    assert events[-1] == AgentDone("completed")
    assert not any(isinstance(event, StateWarning) for event in events)
    assert manager.active_names() == {"regression-fix"}
    assert provider.resource_root == installed.resolve()
    assert provider.reminders
    assert len(set(provider.reminders)) == 1
    preparations = [c for c in audit.commands if "prepare_context.py" in c]
    assert len(preparations) == (0 if scenario == "prepare_missing" else 1)
    results = {
        b.tool_use_id: b for b in blocks(conv.messages, ToolResultBlock)
    }
    for result in results.values():
        assert result.evidence_id
        record = tracker.evidence_store.read_evidence(result.evidence_id)
        assert record.ref.call_id == result.tool_use_id
        assert record.is_error == result.is_error
    ends = {
        event.id: event.result for event in events
        if isinstance(event, ToolCallEnd)
    }
    if scenario in {"success", "prepare_missing"}:
        assert ends["before"].exit_code == 1
        assert ends["after"].exit_code == 0
        for ident in ("before", "after"):
            record = tracker.evidence_store.read_evidence(
                results[ident].evidence_id,
            )
            arguments = json.loads(record.arguments_json)
            assert arguments["command"] == CHECK_COMMAND
            assert record.ref.exit_code == ends[ident].exit_code
            assert record.ref.after.root == str(task.resolve())
            assert record.ref.after.head is not None
            assert results[ident].evidence_id in provider.report
        before = tracker.evidence_store.read_evidence(
            results["before"].evidence_id,
        )
        after = tracker.evidence_store.read_evidence(
            results["after"].evidence_id,
        )
        assert before.ref.after.worktree_hash != after.ref.after.worktree_hash
        assert (task / "request_options.py").read_bytes() != original_source
        if scenario == "prepare_missing":
            assert "准备事实不可用" in provider.report
    else:
        failed = "reference" if scenario == "reference_missing" else "before"
        assert ends[failed].is_error
        assert "edit" not in results and "after" not in results
        assert "尚未验证" in provider.report
        assert (task / "request_options.py").read_bytes() == original_source
    assert (task / "check_request_options.py").read_bytes() == original_checks
    assert (FIXTURE / "request_options.py").read_bytes() == source_fixture
    persisted = [json.loads(line) for line in session.path.read_text(
        encoding="utf-8",
    ).splitlines()]
    stored_results = [
        block for row in persisted if row["t"] == "m"
        for block in row["content"] if block["type"] == "tool_result"
    ]
    assert {b["evidence_id"] for b in stored_results} == {
        b.evidence_id for b in results.values()
    }
    reports = tmp_path / "artifacts"
    reports.mkdir()
    (reports / "report.md").write_text(provider.report, encoding="utf-8")
    print(f"\n本地案例 {scenario}：{tmp_path}")
    print(provider.report)
