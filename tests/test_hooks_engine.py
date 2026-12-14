"""HookEngine 测试：分发/拦截/once/async/prompt 队列/热更/失败隔离。"""

import os
import sys
import time
from pathlib import Path

import pytest

from mewcode.hooks.engine import HookEngine, HookReminder


@pytest.fixture(autouse=True)
def command_backend(monkeypatch):
    """Hook 行为测试独立于宿主机的沙箱后端。"""
    monkeypatch.setenv("MEWCODE_COMMAND_SANDBOX", "off")

PY = sys.executable


def _write(tmp_path, name, content):
    p = tmp_path / name
    p.write_text(content, encoding="utf-8")
    return p


def _yaml(rules):
    return "hooks:\n" + "".join(rules)


def _rule(event, action_lines, if_=""):
    return (
        f"  - event: {event}\n"
        + (f"    if:\n{if_}" if if_ else "")
        + "    action:\n" + action_lines
    )


def _cmd(py_code, extra=""):
    # run 用 YAML plain scalar：反斜杠路径与内嵌双引号都按字面收
    # py_code 内字符串统一用单引号，给 -c "..." 让位
    return (
        "      type: command\n"
        f'      run: {PY} -c "{py_code}"\n' + extra
    )


def _mk(tmp_path, rules_yaml="", logs=None, agent_runner=None):
    logs = logs if logs is not None else []
    p = _write(tmp_path, "hooks.yaml", rules_yaml)
    return (
        HookEngine([p], logs.append, agent_runner=agent_runner),
        p, logs,
    )


class TestFire:
    async def test_command_executes(self, tmp_path):
        out = tmp_path / "out.txt"
        e, _, _ = _mk(tmp_path, _yaml([_rule(
            "user_message",
            _cmd(f"open(r'{out.as_posix()}','w').write('hi')"))]))
        await e.fire("user_message", {"text": "x"})
        assert out.read_text() == "hi"

    async def test_condition_gates(self, tmp_path):
        out = tmp_path / "out.txt"
        e, _, _ = _mk(tmp_path, _yaml([_rule(
            "user_message",
            _cmd(f"open(r'{out.as_posix()}','w').write('hi')"),
            if_="      all: [text(*密码*)]\n")]))
        await e.fire("user_message", {"text": "普通句子"})
        assert not out.exists()
        await e.fire("user_message", {"text": "这里有密码"})
        assert out.exists()

    async def test_once(self, tmp_path):
        cnt = tmp_path / "cnt.txt"
        e, _, _ = _mk(tmp_path, _yaml([_rule(
            "user_message",
            _cmd("open(r'" + cnt.as_posix() + "','a').write('x')",
                 extra="      once: true\n"))]))
        await e.fire("user_message", {})
        await e.fire("user_message", {})
        assert cnt.read_text() == "x"

    async def test_async(self, tmp_path):
        out = tmp_path / "out.txt"
        e, _, _ = _mk(tmp_path, _yaml([_rule(
            "user_message",
            _cmd("import time;time.sleep(0.3);"
                 f"open(r'{out.as_posix()}','w').write('a')",
                 extra="      async: true\n"))]))
        await e.fire("user_message", {})
        assert not out.exists()       # 未等结果
        await e.aclose()
        assert out.exists()

    async def test_prompt_queue(self, tmp_path):
        e, _, _ = _mk(tmp_path, _yaml([_rule(
            "round_start",
            "      type: prompt\n      text: \"轮到 {{round}} 了\"\n")]))
        rem = HookReminder(e)
        await e.fire("round_start", {"round": 3})
        assert rem.reminder_for(3) == "轮到 3 了"
        assert rem.reminder_for(4) is None  # 消费即清

    async def test_exception_isolated(self, tmp_path):
        e, _, logs = _mk(tmp_path, _yaml([_rule(
            "user_message",
            "      type: http\n      url: \"http://nonexistent.invalid\"\n"
            "      timeout: 2\n")]))
        await e.fire("user_message", {})   # 不抛
        assert any("执行失败" in x for x in logs)

    async def test_agent_no_runner(self, tmp_path):
        e, _, logs = _mk(tmp_path, _yaml([_rule(
            "user_message",
            "      type: agent\n      prompt: \"干活\"\n")]))
        await e.fire("user_message", {})
        assert any("未配置执行器" in x for x in logs)

    async def test_agent_runner_dispatched(self, tmp_path):
        got = []
        e, _, _ = _mk(tmp_path, _yaml([_rule(
            "user_message",
            "      type: agent\n      prompt: \"干活\"\n")]),
            agent_runner=got.append)
        await e.fire("user_message", {})
        assert got == ["干活"]


class TestToolPre:
    async def test_allow_on_zero(self, tmp_path):
        e, _, _ = _mk(tmp_path, _yaml([_rule(
            "tool_pre", _cmd("import sys;sys.exit(0)"))]))
        deny = await e.tool_pre("run_command", {"command": "ls"}, "ls")
        assert deny is None

    async def test_deny_on_nonzero(self, tmp_path):
        e, _, _ = _mk(tmp_path, _yaml([_rule(
            "tool_pre", _cmd("import sys;sys.exit(1)",
                             extra='      deny: "拦截 {{arg}}"\n'))]))
        deny = await e.tool_pre("run_command", {"command": "rm x"}, "rm x")
        assert deny == "拦截 rm x"

    async def test_deny_default_stderr(self, tmp_path):
        e, _, _ = _mk(tmp_path, _yaml([_rule(
            "tool_pre",
            _cmd("import sys;sys.stderr.write('reason');sys.exit(2)"))]))
        deny = await e.tool_pre("run_command", {}, "x")
        assert "reason" in deny

    async def test_timeout_is_allow(self, tmp_path):
        e, _, logs = _mk(tmp_path, _yaml([_rule(
            "tool_pre",
            _cmd("import time;time.sleep(5)", extra="      timeout: 1\n"))]))
        deny = await e.tool_pre("run_command", {}, "x")
        assert deny is None
        assert any("超时" in x for x in logs)


class TestHotReload:
    async def test_reload_on_mtime_change(self, tmp_path):
        out = tmp_path / "out.txt"
        e, p, _ = _mk(tmp_path, _yaml([_rule(
            "user_message",
            _cmd(f"open(r'{out.as_posix()}','w').write('old')"))]))
        await e.fire("user_message", {})
        assert out.read_text() == "old"
        out.unlink()
        p.write_text(_yaml([_rule(
            "user_message",
            _cmd(f"open(r'{out.as_posix()}','w').write('new')"))]),
            encoding="utf-8")
        t = p.stat().st_mtime + 5
        os.utime(p, (t, t))
        await e.fire("user_message", {})
        assert out.read_text() == "new"

    async def test_broken_reload_keeps_old(self, tmp_path):
        out = tmp_path / "out.txt"
        e, p, logs = _mk(tmp_path, _yaml([_rule(
            "user_message",
            _cmd(f"open(r'{out.as_posix()}','w').write('ok')"))]))
        p.write_text("hooks: [broken", encoding="utf-8")
        t = p.stat().st_mtime + 5
        os.utime(p, (t, t))
        await e.fire("user_message", {})
        assert out.exists()  # 旧规则仍生效
        assert any("沿用上次版本" in x for x in logs)

    async def test_file_deleted_empties(self, tmp_path):
        out = tmp_path / "out.txt"
        e, p, _ = _mk(tmp_path, _yaml([_rule(
            "user_message",
            _cmd(f"open(r'{out.as_posix()}','w').write('x')"))]))
        p.unlink()
        await e.fire("user_message", {})
        assert not out.exists()


class TestAclose:
    async def test_aclose_waits(self, tmp_path):
        out = tmp_path / "out.txt"
        e, _, _ = _mk(tmp_path, _yaml([_rule(
            "user_message",
            _cmd("import time;time.sleep(0.2);"
                 f"open(r'{out.as_posix()}','w').write('d')",
                 extra="      async: true\n"))]))
        await e.fire("user_message", {})
        await e.aclose()
        assert out.exists()

    async def test_aclose_no_tasks(self, tmp_path):
        e, _, _ = _mk(tmp_path)
        await e.aclose()  # 不抛
