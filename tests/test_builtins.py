"""内置命令测试：Mock host + 真 env 逐条验证副作用。"""

import pytest

from mewcode.commands.base import CommandEnv
from mewcode.commands.builtins import register_builtins
from mewcode.commands.registry import CommandRegistry, dispatch
from mewcode.compaction import Compactor
from mewcode.config import Config
from mewcode.conversation import Conversation
from mewcode.memory.notes import NoteStore
from mewcode.memory.session import SessionStore
from mewcode.permission import PermissionEngine
from mewcode.providers.base import Done, Provider, TextDelta


class FakeProvider(Provider):
    def __init__(self, scripts=()):
        self.scripts = list(scripts)

    async def stream(self, messages, *, system=None, tools=None):
        for ev in self.scripts.pop(0) if self.scripts else [Done("x", None)]:
            if isinstance(ev, BaseException):
                raise ev
            yield ev


class Host:
    def __init__(self):
        self.shown = []
        self.sent = []
        self.plan = None
        self.quit_called = False
        self.toolbar_refreshed = False

    def show(self, text, level="info"):
        self.shown.append((level, text))

    async def send_prompt(self, text):
        self.sent.append(text)

    def set_plan(self, on):
        self.plan = on

    def status_info(self):
        return {"session_id": "test-id"}

    def refresh_toolbar(self):
        self.toolbar_refreshed = True

    def quit(self):
        self.quit_called = True


@pytest.fixture
def env(tmp_path):
    conv = Conversation()
    cfg = Config(protocol="openai", model="m1", base_url="http://x",
                 api_key="k")
    store = SessionStore(tmp_path)
    store.bind(conv)
    store.new_session()
    conv.listener = store
    return CommandEnv(
        conv=conv,
        compactor=Compactor(tmp_path, "openai", 200_000, 8192),
        provider=FakeProvider(),
        config=cfg,
        permission=PermissionEngine(tmp_path),
        session_store=store,
        note_store=NoteStore(tmp_path / "p", tmp_path / "h"),
    )


@pytest.fixture
def reg(env):
    r = CommandRegistry()
    register_builtins(r, env)
    return r


async def run(reg, host, text):
    assert await dispatch(text, host, reg) is True


class TestBasics:
    async def test_help_lists_all(self, reg, env):
        h = Host()
        await run(reg, h, "/help")
        text = h.shown[0][1]
        for name in ("help", "compact", "clear", "plan", "do", "session",
                     "memory", "permission", "status", "review", "exit"):
            assert f"/{name}" in text

    async def test_plan_do(self, reg, env):
        h = Host()
        await run(reg, h, "/plan")
        assert h.plan is True
        await run(reg, h, "/do")
        assert h.plan is False

    async def test_permission(self, reg, env):
        h = Host()
        await run(reg, h, "/permission")
        assert "default" in h.shown[-1][1]
        await run(reg, h, "/permission strict")
        assert env.permission.mode == "strict" and h.toolbar_refreshed
        await run(reg, h, "/mode bogus")
        assert h.shown[-1][0] == "warn"  # 别名 + 非法值

    async def test_status(self, reg, env):
        h = Host()
        env.conv.add("user", "hi")
        await run(reg, h, "/status")
        text = h.shown[-1][1]
        assert "m1" in text and "test-id" in text and "消息数: 1" in text

    async def test_exit(self, reg, env):
        h = Host()
        await run(reg, h, "/quit")  # 别名
        assert h.quit_called

    async def test_review(self, reg, env):
        h = Host()
        await run(reg, h, "/review")
        assert "未提交的改动" in h.sent[0]
        await run(reg, h, "/review src/x.py")
        assert "src/x.py" in h.sent[1]

    async def test_memory(self, reg, env):
        h = Host()
        await run(reg, h, "/memory")
        assert any("用户记忆" in t for _, t in h.shown)

    async def test_clear(self, reg, env):
        env.conv.add("user", "hi")
        old_file = env.session_store._file
        h = Host()
        await run(reg, h, "/clear")
        assert len(env.conv.messages) == 0
        assert env.session_store._file != old_file


class TestSession:
    async def test_list_and_load(self, reg, env):
        env.conv.add("user", "第一条消息")
        h = Host()
        await run(reg, h, "/session")
        assert "可恢复会话" in h.shown[-1][1]
        await run(reg, h, "/session 1")
        assert "已恢复会话" in h.shown[-1][1]

    async def test_resume_alias(self, reg, env):
        env.conv.add("user", "x")
        h = Host()
        await run(reg, h, "/resume")
        assert "可恢复会话" in h.shown[-1][1]

    async def test_load_missing(self, reg, env):
        h = Host()
        await run(reg, h, "/session 99")
        assert h.shown[-1][0] == "warn"

    async def test_disabled(self, tmp_path):
        env = CommandEnv(
            conv=Conversation(),
            compactor=Compactor(tmp_path, "openai", 200_000, 8192),
            provider=FakeProvider(),
            config=Config(protocol="openai", model="m",
                          base_url="http://x", api_key="k"),
        )
        r = CommandRegistry()
        register_builtins(r, env)
        h = Host()
        await run(r, h, "/session")
        assert "已禁用" in h.shown[-1][1]
