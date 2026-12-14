"""Skill 接线测试：/skills 命令、skill 斜杠分发、/clear 联动、内置样板。"""

from pathlib import Path

import pytest

from mewcode.commands.base import CommandEnv
from mewcode.commands.builtins import register_builtins
from mewcode.commands.registry import CommandRegistry, dispatch
from mewcode.compaction import Compactor
from mewcode.config import Config
from mewcode.conversation import Conversation
from mewcode.providers.base import Done, Provider, TextDelta
from mewcode.skills import scan_layers
from mewcode.skills.manager import SkillManager
from mewcode.tools.base import Tool, ToolContext, ToolResult
from mewcode.tools.registry import ToolRegistry
from mewcode.tui.app import _skill_command

BUILTIN_DIR = (
    Path(__file__).parent.parent / "src" / "mewcode" / "skills" / "builtin"
)
TOOL_NAMES = {"run_command", "read_file", "search_code", "write_file",
              "edit_file", "find_files"}


class FakeProvider(Provider):
    def __init__(self, scripts=()):
        self.scripts = list(scripts)

    async def stream(self, messages, *, system=None, tools=None):
        for ev in self.scripts.pop(0) if self.scripts else [Done("x", None)]:
            yield ev


class _T(Tool):
    def __init__(self, name):
        self.name = name

    async def run(self, ctx, **kw):
        return ToolResult("ok")


class Host:
    def __init__(self):
        self.shown = []
        self.sent = []

    def show(self, text, level="info"):
        self.shown.append((level, text))

    async def send_prompt(self, text, *, turn=None):
        self.sent.append(text)

    def set_plan(self, on):
        pass

    def status_info(self):
        return {}

    def refresh_toolbar(self):
        pass

    def quit(self):
        pass


def _env(tmp_path, scripts=None):
    conv = Conversation()
    cfg = Config(protocol="openai", model="m1", base_url="http://x",
                 api_key="k")
    reg = ToolRegistry()
    for n in TOOL_NAMES:
        reg.register(_T(n))
    known = TOOL_NAMES | {"skill"}
    index, errors = scan_layers([("builtin", BUILTIN_DIR)], known)
    mgr = SkillManager(reg, cfg, lambda c: FakeProvider(scripts), conv,
                       index, errors, known)
    env = CommandEnv(
        conv=conv,
        compactor=Compactor(tmp_path, "openai", 200_000, 8192),
        provider=FakeProvider(), config=cfg,
        skill_manager=mgr,
        tool_ctx=ToolContext(cwd=tmp_path),
    )
    cmd_reg = CommandRegistry()
    register_builtins(cmd_reg, env)
    return env, mgr, cmd_reg


def test_builtin_scanned():
    """三个内置样板全部进索引（白名单校验通过）。"""
    index, errors = scan_layers([("builtin", BUILTIN_DIR)], TOOL_NAMES | {"skill"})
    assert not errors
    assert {"commit", "code-review", "test"} <= set(index)
    assert index["test"].mode == "fork" and index["test"].history == 5


async def test_skills_command(tmp_path):
    env, mgr, cmd_reg = _env(tmp_path)
    h = Host()
    assert await dispatch("/skills", h, cmd_reg)
    text = h.shown[0][1]
    for n in ("commit", "code-review", "test"):
        assert f"/{n}" in text


async def test_skill_command_shared(tmp_path):
    env, mgr, cmd_reg = _env(tmp_path)
    cmd_reg.register(
        __import__("mewcode.commands", fromlist=["Command"]).Command(
            name="commit", handler=_skill_command(env, "commit"),
            kind="prompt", desc="d",
        )
    )
    h = Host()
    await dispatch("/commit 修复登录", h, cmd_reg)
    assert "commit" in mgr.active_names()
    assert h.sent == ["修复登录"]


async def test_skill_command_fork(tmp_path):
    env, mgr, cmd_reg = _env(
        tmp_path, scripts=[[TextDelta("全部通过"), Done("x", None)]]
    )
    h = Host()
    await _skill_command(env, "test")(h, "")
    assert any("独立执行结果" in s and "全部通过" in s for s in h.sent)


async def test_clear_resets_active(tmp_path):
    env, mgr, cmd_reg = _env(tmp_path)
    await mgr.activate("commit")
    assert mgr.active_names()
    h = Host()
    await dispatch("/clear", h, cmd_reg)
    assert not mgr.active_names()


async def test_index_text(tmp_path):
    env, mgr, _ = _env(tmp_path)
    text = mgr.index_text()
    assert "可用 Skills" in text and "/commit" in text
