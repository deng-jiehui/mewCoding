"""PermissionEngine 五层管线单测。"""

from pathlib import Path

import pytest
import yaml

from mewcode.permission import PermissionEngine, Rule


class FakeTool:
    def __init__(self, name, sandbox_path_param="path"):
        self.name = name
        self.sandbox_path_param = sandbox_path_param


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

        async def ask(n, d):
            called.append(1)
            return "y"

        v = await e.decide(CMD, {"command": "npm test"}, ask=ask)
        assert v.action == "deny" and not called  # strict 不弹窗

    async def test_permissive_allows(self, tmp_path):
        e = engine("permissive", tmp_path)
        v = await e.decide(CMD, {"command": "npm test"}, ask=None)
        assert v.action == "allow"

    async def test_default_asks(self, tmp_path):
        e = engine("default", tmp_path)

        async def ask(n, d):
            assert n == "run_command" and "npm" in d
            return "n"

        v = await e.decide(CMD, {"command": "npm test"}, ask=ask)
        assert v.action == "deny" and "拒绝" in v.reason


class TestHITL:
    async def test_y_once_no_memory(self, tmp_path):
        e = engine("default", tmp_path)
        calls = []

        async def ask(n, d):
            calls.append(d)
            return "y"

        await e.decide(CMD, {"command": "npm i"}, ask=ask)
        await e.decide(CMD, {"command": "npm i"}, ask=ask)
        assert len(calls) == 2  # 本次不记忆

    async def test_a_session_memory(self, tmp_path):
        e = engine("default", tmp_path)
        calls = []

        async def ask(n, d):
            calls.append(d)
            return "a"

        await e.decide(CMD, {"command": "npm i"}, ask=ask)
        v = await e.decide(CMD, {"command": "npm i"}, ask=ask)
        assert len(calls) == 1 and v.action == "allow"

    async def test_p_persists_local_rules(self, tmp_path):
        e = engine("default", tmp_path)

        async def ask(n, d):
            return "p"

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
