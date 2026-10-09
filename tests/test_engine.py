"""PermissionEngine 五层管线单测。"""

import asyncio
from pathlib import Path

import pytest
import yaml

from mewcode.permission import PermissionEngine, Rule


def _fut(ans):
    """ask 工厂的 Future：预置答复结果。"""
    f = asyncio.get_running_loop().create_future()
    f.set_result(ans)
    return f


class FakeTool:
    def __init__(self, name, sandbox_path_param="path"):
        self.name = name
        self.sandbox_path_param = sandbox_path_param

    def rule_arg(self, arguments):
        # 镜像 Tool.rule_arg/run_command 语义：run_command 取 command
        param = (
            "command" if self.name == "run_command"
            else self.sandbox_path_param
        )
        v = arguments.get(param) if param else None
        return None if v is None else str(v)


CMD = FakeTool("run_command", sandbox_path_param=None)
READ = FakeTool("read_file")
EDIT = FakeTool("edit_file")


def engine(mode="default", cwd=None, **kw):
    return PermissionEngine(cwd or Path.cwd(), mode=mode, **kw)


class TestLayers:
    async def test_blacklist_beats_everything(self, tmp_path):
        e = engine("permissive", tmp_path)
        v = await e.decide(CMD, {"command": "rm -rf /"}, ask=None)
        assert v.action == "deny" and "黑名单" in v.reason

    async def test_sandbox_escape(self, tmp_path):
        e = engine("permissive", tmp_path)
        v = await e.decide(READ, {"path": "../../etc/passwd"}, ask=None)
        assert v.action == "deny" and "沙箱" in v.reason

    async def test_sandbox_ok(self, tmp_path):
        e = engine("permissive", tmp_path)
        v = await e.decide(READ, {"path": "src/a.py"}, ask=None)
        assert v.action == "allow"

    async def test_rule_hit_skips_mode(self, tmp_path):
        e = engine("strict", tmp_path)
        e.rules.add_session(
            Rule("allow", "run_command", "git *", "session")
        )
        v = await e.decide(CMD, {"command": "git log"}, ask=None)
        assert v.action == "allow"


class TestModes:
    async def test_strict_no_rule_denies_silently(self, tmp_path):
        e = engine("strict", tmp_path)
        called = []

        def ask(n, d):
            called.append(1)
            return _fut("y")

        v = await e.decide(CMD, {"command": "npm test"}, ask=ask)
        assert v.action == "deny" and not called  # strict 不弹窗

    async def test_permissive_allows(self, tmp_path):
        e = engine("permissive", tmp_path)
        v = await e.decide(CMD, {"command": "npm test"}, ask=None)
        assert v.action == "allow"

    async def test_default_asks(self, tmp_path):
        e = engine("default", tmp_path)

        def ask(n, d):
            assert n == "run_command" and "npm" in d
            return _fut("n")

        v = await e.decide(CMD, {"command": "npm test"}, ask=ask)
        assert v.action == "deny" and "拒绝" in v.reason


class TestHITL:
    async def test_y_once_no_memory(self, tmp_path):
        e = engine("default", tmp_path)
        calls = []

        def ask(n, d):
            calls.append(d)
            return _fut("y")

        await e.decide(CMD, {"command": "npm i"}, ask=ask)
        await e.decide(CMD, {"command": "npm i"}, ask=ask)
        assert len(calls) == 2  # 本次不记忆

    async def test_a_session_memory(self, tmp_path):
        e = engine("default", tmp_path)
        calls = []

        def ask(n, d):
            calls.append(d)
            return _fut("a")

        await e.decide(CMD, {"command": "npm i"}, ask=ask)
        v = await e.decide(CMD, {"command": "npm i"}, ask=ask)
        assert len(calls) == 1 and v.action == "allow"

    async def test_p_persists_local_rules(self, tmp_path):
        e = engine("default", tmp_path)

        def ask(n, d):
            return _fut("p")

        await e.decide(CMD, {"command": "npm i"}, ask=ask)
        f = tmp_path / ".mewcode" / "rules.local.yaml"
        assert f.exists()
        data = yaml.safe_load(f.read_text("utf-8"))
        assert data["rules"] == [{"allow": "run_command(npm i)"}]

        # 新引擎重新加载后可命中（持久生效）
        e2 = engine("default", tmp_path)
        e2.load_rules(local=f)
        v = await e2.decide(CMD, {"command": "npm i"}, ask=None)
        assert v.action == "allow"

    async def test_no_ask_channel_denies(self, tmp_path):
        e = engine("default", tmp_path)
        v = await e.decide(CMD, {"command": "x"}, ask=None)
        assert v.action == "deny"

    async def test_future_channel_deferred(self, tmp_path):
        """Future 通道：UI 稍后 set_result，decide 挂起等待后放行。"""
        e = engine("default", tmp_path)
        fut = asyncio.get_running_loop().create_future()

        def ask(n, d):
            return fut  # 未答复的 pending future

        # 模拟 UI 稍后答复（不在 decide 调用栈内完成）
        asyncio.get_running_loop().call_later(0.01, fut.set_result, "y")
        v = await e.decide(CMD, {"command": "npm t"}, ask=ask)
        assert v.action == "allow"
