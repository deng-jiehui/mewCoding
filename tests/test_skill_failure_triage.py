"""完整诊断开发案例：预设响应驱动真实工具，不衡量模型归因能力。"""

from html import unescape
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

from mewcode.agent.events import (
    AgentDone, StateWarning, ToolCallEnd, ToolCallStart,
)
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
from mewcode.tools import default_registry
from mewcode.tools.base import ToolContext


PROJECT = Path(__file__).resolve().parents[1]
SKILL = PROJECT / "src/mewcode/skills/builtin/failure-triage"
FIXTURE = PROJECT / "tests/fixtures/skills/failure_triage"
PRODUCT = PROJECT / "tests/fixtures/skills/regression_fix/request_options.py"
SCENARIOS = [
    "environment", "product", "assumption", "prepare_missing", "probe_denied",
]
EXPECTED = {
    "environment": (
        "目录假设：保持解释器、导入调用及模块文件不变，只切换执行目录；"
        "预期 empty 中找不到模块，app 中能够导入。",
        "环境与执行条件：原目录缺少本地模块搜索入口。模块在约定目录可导入；"
        "本次没有验证旧参数等产品行为。",
        "按 app 目录入口重新执行原任务，无需安装同名依赖。",
    ),
    "product": (
        "产品假设：约定要求旧参数等效；保持解释器、目录、实现和数值不变，"
        "只改变参数名；预期旧参数触达函数后报错，新参数返回 10。",
        "产品代码：已触达 build_request，旧 timeout 缺少映射，违反已读取的约定；"
        "新参数成功不能证明旧参数可用。",
        "经用户授权后补齐别名映射，并重放目标及保留行为。",
    ),
    "assumption": (
        "测试假设：约定为 sorted 默认升序；固定解释器、输入和调用，"
        "只比较断言预期；预期降序断言失败，升序断言成功。",
        "测试或调用假设：实际结果是 [1, 2, 3]，降序断言与明确的升序约定冲突；"
        "不是仅凭放宽断言就认定实现正确。",
        "确认业务仍要求升序后，经授权调整错误断言，保留原实现。",
    ),
}
REQUESTS = {
    "environment": "从 empty 目录直接导入本地模块失败，先确认是否是执行条件问题。",
    "product": "旧 timeout=10 调用报错，请区分环境问题和实现违反约定。",
    "assumption": "sorted 返回值未通过降序断言，请核对测试预期是否符合约定。",
}


def blocks(messages, block_type):
    return [
        block for message in messages if isinstance(message.content, list)
        for block in message.content if isinstance(block, block_type)
    ]


def stdout(result):
    """只判断实际标准输出，避免把 traceback 中的命令原文当成执行结果。"""
    content = result.content.split("\n<evidence", 1)[0]
    return content.split("stdout:\n", 1)[1].split("\nstderr:\n", 1)[0]


def probe_commands(kind):
    """固定开发输入；实际解释器和执行目录随探测输出，不能由候选反推。"""
    context = (
        "import os, sys; os.chdir('{directory}'); "
        "print('python=' + sys.executable, flush=True); "
        "print('cwd=' + os.getcwd(), flush=True); "
    )
    if kind == "environment":
        code = "import request_options; print('IMPORTED', flush=True)"
        programs = [
            context.format(directory=d) + code for d in ("empty", "app")
        ]
    elif kind == "product":
        code = (
            "import request_options; print('TARGET_REACHED', flush=True); "
            "print(request_options.build_request({parameter}=10))"
        )
        programs = [
            context.format(directory="app") + code.format(parameter=p)
            for p in ("timeout", "request_timeout")
        ]
    else:
        code = (
            "result = sorted([3, 1, 2]); print(result, flush=True); "
            "assert result == {expected}"
        )
        programs = [
            context.format(directory="app") + code.format(expected=expected)
            for expected in ("[3, 2, 1]", "[1, 2, 3]")
        ]
    return [f'"{sys.executable}" -B -X utf8 -c "{code}"' for code in programs]


class LocalTriageProvider(Provider):
    """顺序和假设为测试输入；路径、观察和引用必须来自真实工具回灌。"""

    def __init__(self, scenario):
        self.kind = scenario if scenario in EXPECTED else "environment"
        self.commands = probe_commands(self.kind)
        self.resource_root = None
        self.prepared = None
        self.reminders = []
        self.report = ""

    def next_response(self, messages):
        results = {b.tool_use_id: b for b in blocks(messages, ToolResultBlock)}
        if not results:
            return ToolCallDone("activate", "skill", {
                "name": "failure-triage", "args": "仅诊断失败原因，不修改文件",
            })
        reminders = blocks(messages, ReminderBlock)
        assert len(reminders) == 1
        self.reminders.append(reminders[0].text)
        if self.resource_root is None:
            activated = results["activate"]
            assert not activated.is_error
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
                assert facts["interpreters"]["actual"] is None
                assert facts["interpreters"]["status"] == "unverified"
                assert facts["failure_context"]["status"] == "not_provided"
                assert "pyproject.toml" in facts["configs"]["paths"]
            else:
                assert "准备事实不可用" in context[2]
        assert str(self.resource_root) in reminders[0].text
        assert "<skill-context" in reminders[0].text

        for call_id, result in results.items():
            if result.is_error:
                assert call_id == "probe_b"
                partial = results["probe_a"]
                assert "ModuleNotFoundError" in partial.content
                assert "IMPORTED" not in stdout(partial)
                self.report = (
                    "事实：A 在导入目标前报告 ModuleNotFoundError。\n"
                    f"A 证据：{partial.evidence_id}\n"
                    f"B 未完成：{result.content}\n拒绝证据：{result.evidence_id}\n"
                    f"假设与预期：{EXPECTED[self.kind][0]}\n"
                    "结论：未知。缺少 B 的实际结果，不能确认目录是原因，"
                    "也不能认定产品缺陷或探测已成功。\n"
                    "下一步：获得执行授权或请用户提供相同条件下 B 的结果；不绕过限制。\n"
                    "限制：仅诊断，文件未修改；本地预设响应不代表真实模型能力。"
                )
                return TextDelta(self.report)

        references = self.resource_root / "references"
        if "index" not in results:
            return ToolCallDone("index", "read_file", {
                "path": str(references / "index.md"),
            })
        if self.kind == "environment" and "experience" not in results:
            match = re.search(
                r"\]\((environment\.md)#仓库根目录不等于执行目录\)",
                results["index"].content,
            )
            assert match is not None
            return ToolCallDone("experience", "read_file", {
                "path": str(references / match[1]), "offset": 26, "limit": 20,
            })
        if "method" not in results:
            match = re.search(r"\]\((probes\.md)\)", results["index"].content)
            assert match is not None
            return ToolCallDone("method", "read_file", {
                "path": str(references / match[1]),
            })
        for call_id, path in (
            ("contract", "CONTRACT.md"), ("source", "app/request_options.py"),
        ):
            if call_id not in results:
                return ToolCallDone(call_id, "read_file", {"path": path})
        for i, call_id in enumerate(("probe_a", "probe_b")):
            if call_id not in results:
                return ToolCallDone(call_id, "run_command", {
                    "command": self.commands[i], "timeout": 10,
                })

        a, b = results["probe_a"], results["probe_b"]
        assert "exit code: 1" in a.content
        assert "exit code: 0" in b.content
        if self.kind == "environment":
            assert "ModuleNotFoundError" in a.content
            assert "IMPORTED" not in stdout(a) and "IMPORTED" in stdout(b)
            observation = "A 未找到本地模块，B 成功导入；本次仅改变执行目录。"
        elif self.kind == "product":
            assert "旧参数 timeout 与 request_timeout 等效" in (
                results["contract"].content
            )
            assert 'options.pop("request_timeout", 30)' in (
                results["source"].content
            )
            assert "TARGET_REACHED" in stdout(a)
            assert "TARGET_REACHED" in stdout(b)
            assert "TypeError: 不支持的参数: timeout" in a.content
            assert "'request_timeout': 10" in stdout(b)
            observation = "A 触达函数后拒绝旧参数，B 以新参数返回 10。"
        else:
            assert "默认升序" in results["contract"].content
            assert "[1, 2, 3]" in stdout(a) and "[1, 2, 3]" in stdout(b)
            assert "AssertionError" in a.content
            observation = "两侧实际均返回 [1, 2, 3]；降序断言失败，升序断言通过。"
        limitation = "真实模型自主归因效果未评测。"
        if not self.prepared:
            limitation = "准备事实不可用，结论仅基于当前读取与实际探测。" + limitation
        self.report = (
            f"事实：{observation}\n"
            f"A 证据：{a.evidence_id}\nB 证据：{b.evidence_id}\n"
            f"约定证据：{results['contract'].evidence_id}\n"
            f"源码证据：{results['source'].evidence_id}\n"
            f"假设与预期：{EXPECTED[self.kind][0]}\n"
            f"结论：{EXPECTED[self.kind][1]}\n"
            f"下一步：{EXPECTED[self.kind][2]}\n"
            f"限制：仅诊断，文件未修改；{limitation}"
        )
        return TextDelta(self.report)

    async def stream(self, messages, *, system=None, tools=None):
        response = self.next_response(messages)
        if isinstance(response, ToolCallDone):
            assert response.name in {spec.name for spec in tools}
            if response.id == "probe_a":
                yield TextDelta("探测前假设与预期：" + EXPECTED[self.kind][0])
        yield response
        yield Done("local-scripted", None)


class ToolAudit:
    """沿原 Hook 观察工具调用，只在异常案例拒绝 B，不替换工具输出。"""

    def __init__(self, denied_command=None):
        self.denied_command = denied_command
        self.commands = []

    async def tool_pre(self, name, args, rule_arg):
        if name == "run_command":
            self.commands.append(args["command"])
            if args["command"] == self.denied_command:
                return "本地案例拒绝 B 探测"
        return None

    async def fire(self, event, payload):
        pass


def no_remote_provider(_config):
    raise AssertionError("本地案例禁止创建远程 Provider")


@pytest.mark.parametrize("scenario", SCENARIOS)
async def test_failure_triage_complete_local_flow(
    tmp_path, monkeypatch, scenario,
):
    monkeypatch.delenv("PYTHONPATH", raising=False)
    task = tmp_path / "诊断项目"
    (task / "app").mkdir(parents=True)
    (task / "empty").mkdir()
    shutil.copyfile(PRODUCT, task / "app/request_options.py")
    shutil.copyfile(FIXTURE / "CONTRACT.md", task / "CONTRACT.md")
    (task / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    (task / ".gitignore").write_text(".mewcode/\n", encoding="utf-8")
    for args in (("init", "-q"), ("add", "."), (
        "-c", "user.name=Local", "-c", "user.email=local@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", "local fixture",
    )):
        subprocess.run(
            ["git", "-C", str(task), *args], check=True,
            capture_output=True, timeout=10,
        )
    originals = {
        p.relative_to(task): p.read_bytes()
        for p in task.rglob("*") if p.is_file() and ".git" not in p.parts
    }
    source_fixture = PRODUCT.read_bytes()
    installed = tmp_path / "installed-skills/failure-triage"
    omitted = (
        "prepare_context.py" if scenario == "prepare_missing" else "unused"
    )
    shutil.copytree(SKILL, installed, ignore=shutil.ignore_patterns(
        omitted, "__pycache__",
    ))
    session = SessionStore(task)
    conv = Conversation(listener=session)
    session.bind(conv)
    session.new_session(session_id="failure-triage-local")
    provider = LocalTriageProvider(scenario)
    conv.add("user", (
        f"{REQUESTS[provider.kind]}\n失败命令：{provider.commands[0]}\n"
        "执行起点是当前任务目录；CONTRACT.md 是固定约定。"
        "请仅诊断，不修改代码、断言或依赖。"
    ))
    registry = default_registry()
    known = {spec.name for spec in registry.specs()}
    index, errors = scan_layers([("builtin", installed.parent)], known)
    assert not errors
    config = Config(
        protocol="openai", model="local", base_url="unused", api_key="unused",
    )
    manager = SkillManager(
        registry, config, no_remote_provider, conv, index, errors, known,
    )
    registry.register(SkillTool(manager))
    tracker = StateTracker(task, session.session_id, "main")
    audit = ToolAudit(
        provider.commands[1] if scenario == "probe_denied" else None,
    )
    loop = AgentLoop(
        provider, registry, ToolContext(
            cwd=task, hooks=audit,
            permission=PermissionEngine(task, mode="permissive"),
        ), reminder=SkillReminder(manager), state_tracker=tracker,
    )
    events = [event async for event in loop.run(
        conv, system=manager.index_text(), tools=registry.specs(),
    )]
    assert events[-1] == AgentDone("completed")
    assert not any(isinstance(event, StateWarning) for event in events)
    assert manager.active_names() == {"failure-triage"}
    assert provider.resource_root == installed.resolve()
    assert provider.prepared == (scenario != "prepare_missing")
    assert provider.reminders and len(set(provider.reminders)) == 1
    assert "## 根据观察收窄结论" not in provider.reminders[0]
    assert "## 开发来源与验证范围" not in provider.reminders[0]
    preparations = [c for c in audit.commands if "prepare_context.py" in c]
    assert len(preparations) == (0 if scenario == "prepare_missing" else 1)
    starts = [e for e in events if isinstance(e, ToolCallStart)]
    assert not {"write_file", "edit_file"} & {e.name for e in starts}
    assert [e.input["command"] for e in starts if e.name == "run_command"] == (
        provider.commands
    )
    ends = {e.id: e.result for e in events if isinstance(e, ToolCallEnd)}
    results = {
        b.tool_use_id: b for b in blocks(conv.messages, ToolResultBlock)
    }
    assert ("experience" in results) == (provider.kind == "environment")
    if "experience" in results:
        assert "## 仓库根目录不等于执行目录" in results["experience"].content
        assert "## 代理开关与状态码不能确定根因" not in results["experience"].content
    assert "成对探测" in results["method"].content
    for result in results.values():
        assert result.evidence_id
        record = tracker.evidence_store.read_evidence(result.evidence_id)
        assert record.ref.call_id == result.tool_use_id
        assert record.is_error == result.is_error
        assert result.content.startswith(record.content)
    assert ends["probe_a"].exit_code == 1
    assert not ends["probe_a"].is_error
    assert ends["probe_b"].is_error == (scenario == "probe_denied")
    assert ends["probe_b"].exit_code == (
        None if scenario == "probe_denied" else 0
    )
    for i, call_id in enumerate(("probe_a", "probe_b")):
        result = results[call_id]
        record = tracker.evidence_store.read_evidence(result.evidence_id)
        arguments = json.loads(record.arguments_json)
        assert arguments["command"] == provider.commands[i]
        assert record.ref.exit_code == ends[call_id].exit_code
        assert result.evidence_id in provider.report
        if not result.is_error:
            assert record.ref.after.root == str(task.resolve())
            assert record.ref.after.head is not None
            assert f"python={sys.executable}" in result.content
            directory = (
                "empty" if provider.kind == "environment" and i == 0 else "app"
            )
            assert f"cwd={task / directory}" in result.content
            assert record.ref.before.worktree_hash == (
                record.ref.after.worktree_hash
            )
    if scenario == "probe_denied":
        assert "结论：未知" in provider.report and "下一步：" in provider.report
        assert "IMPORTED" not in results["probe_b"].content
    else:
        assert EXPECTED[provider.kind][1] in provider.report
        assert results["contract"].evidence_id in provider.report
        assert results["source"].evidence_id in provider.report
    if scenario == "prepare_missing":
        assert "准备事实不可用" in provider.report
    for path, content in originals.items():
        assert (task / path).read_bytes() == content
    assert PRODUCT.read_bytes() == source_fixture
    changed = subprocess.run(
        ["git", "-C", str(task), "status", "--porcelain"],
        check=True, capture_output=True, timeout=10,
    )
    assert not changed.stdout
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
    stored_texts = [
        block["text"] for row in persisted if row["t"] == "m"
        for block in row["content"] if block["type"] == "text"
    ]
    assert provider.report in stored_texts
    reports = tmp_path / "artifacts"
    reports.mkdir()
    (reports / "report.md").write_text(provider.report, encoding="utf-8")
    print(f"\n本地诊断 {scenario}：{tmp_path}")
    print(provider.report)
