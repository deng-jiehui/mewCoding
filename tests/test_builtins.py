"""内置命令测试：Mock host + 真 env 逐条验证副作用。"""

import os
import time

import pytest
from unittest.mock import AsyncMock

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
        self.session_choices = []
        self.selected_session = None

    def show(self, text, level="info"):
        self.shown.append((level, text))

    async def send_prompt(self, text):
        self.sent.append(text)

    async def select_session(self, candidates):
        self.session_choices.append(candidates)
        return self.selected_session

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
    async def test_manual_compact_counts_current_request_prefix(
        self, env, tmp_path,
    ):
        from mewcode.context.runtime import StateTracker
        from mewcode.providers.base import ToolSpec
        from test_compaction_snapshot import _tail
        from test_context_acceptance import CandidateProvider

        env.compactor = Compactor(tmp_path, 'openai', 50000, 4096)
        env.context_tracker = StateTracker(tmp_path, 'task', 'main')
        env.provider = CandidateProvider()
        env.conv.add('user', '只允许修改 auth.py。')
        for message in _tail():
            env.conv.add(message.role, message.content)
        env.request_context = lambda: (
            '系统提示' * 30000,
            [ToolSpec('read', '工具说明' * 10000, {'type': 'object'})],
        )
        registry = CommandRegistry()
        register_builtins(registry, env)
        host = Host()

        await run(registry, host, '/compact')

        assert env.provider.calls == 1
        assert env.context_tracker.snapshot_boundary is not None
        assert any('blocked' in text for _, text in host.shown)

    async def test_compact_uses_context_tracker(self, env):
        from mewcode.context.runtime import StateTracker

        tracker = StateTracker(env.compactor.offloader._dir.parent.parent,
                               "task", "main")
        env.context_tracker = tracker
        env.compactor.before_request = AsyncMock(return_value=([], []))
        registry = CommandRegistry()
        register_builtins(registry, env)
        host = Host()

        await run(registry, host, "/compact")

        assert (
            env.compactor.before_request.await_args.kwargs["tracker"]
            is tracker
        )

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
    async def test_resume_reuses_existing_session_file(self, env):
        env.conv.add("user", "旧会话")
        target = env.session_store._file
        env.session_store.new_session()
        env.conv.clear()
        env.conv.add("user", "当前会话")
        host = Host()
        reg = CommandRegistry()
        register_builtins(reg, env)
        await run(reg, host, f"/resume {target.stem}")

        assert env.session_store._file == target
        assert len(env.session_store.list_sessions()) == 2
        assert env.conv.messages[0].content[0].text == "旧会话"

    async def test_resume_restores_context_snapshot(self, env):
        from mewcode.context.policy import parse_summary_output
        from mewcode.context.runtime import StateTracker

        env.conv.add("user", "旧任务")
        target = env.session_store._file
        old_tracker = StateTracker(
            target.parent.parent.parent, target.stem, "main",
        )
        await old_tracker.apply_summary_candidate(
            parse_summary_output(
                '{"summary":"旧状态","contract_changes":[{'
                '"source_id":"msg-0","changes":[{'
                '"operation":"add","kind":"scope","text":"保留旧范围",'
                '"source_quote":"保留旧范围"}]}],"state_changes":{}}'
            ),
            sources={"msg-0": ("user", "保留旧范围")},
            boundary={"through_message": "msg-0", "coverage": "complete"},
            cwd=target.parent.parent.parent,
        )
        env.session_store.new_session()
        env.conv.clear()
        env.context_tracker = StateTracker(
            target.parent.parent.parent, env.session_store.session_id, "main",
        )
        registry = CommandRegistry()
        register_builtins(registry, env)
        host = Host()

        await run(registry, host, f"/resume {target.stem}")

        assert env.context_tracker.contract.revision == 1
        assert env.context_tracker.snapshot_boundary["through_message"] == "msg-0"

    @pytest.mark.parametrize("count", [2, 3])
    async def test_equal_mtime_requires_choice(self, reg, env, count):
        store = env.session_store
        paths = []
        for i in range(count):
            if i:
                store.new_session()
                env.conv.clear()
            env.conv.add("user", f"会话{i}")
            paths.append(store._file)
        stamp = time.time_ns()
        for path in paths:
            os.utime(path, ns=(stamp, stamp))

        h = Host()
        h.selected_session = paths[0].stem
        await run(reg, h, "/resume 1")

        assert len(h.session_choices) == 1
        assert {m.path for m in h.session_choices[0]} == set(paths)
        assert env.conv.messages[0].content[0].text == "会话0"
        assert f"已恢复会话 {paths[0].stem}" in h.shown[-1][1]
        assert all(path.exists() for path in paths)

    async def test_cancel_equal_mtime_keeps_current_session(self, reg, env):
        store = env.session_store
        env.conv.add("user", "旧会话")
        old_path = store._file
        store.new_session()
        env.conv.clear()
        env.conv.add("user", "当前会话")
        current_path = store._file
        before = current_path.read_bytes()
        stamp = time.time_ns()
        for path in (old_path, current_path):
            os.utime(path, ns=(stamp, stamp))

        h = Host()
        await run(reg, h, "/resume 1")

        assert len(h.session_choices) == 1
        assert store._file == current_path
        assert current_path.read_bytes() == before
        assert env.conv.messages[0].content == "当前会话"
        assert len(store.list_sessions()) == 2
        assert "取消" in h.shown[-1][1]

    async def test_exact_id_skips_equal_mtime_choice(self, reg, env):
        store = env.session_store
        env.conv.add("user", "指定会话")
        target = store._file
        store.new_session()
        env.conv.clear()
        stamp = time.time_ns()
        for path in (target, store._file):
            os.utime(path, ns=(stamp, stamp))

        h = Host()
        await run(reg, h, f"/resume {target.stem}")

        assert h.session_choices == []
        assert env.conv.messages[0].content[0].text == "指定会话"

    async def test_ambiguous_prefix_requires_choice(self, reg, env):
        store = env.session_store
        env.conv.add("user", "旧会话")
        target = store._file
        store.new_session()
        env.conv.clear()
        h = Host()
        h.selected_session = target.stem

        await run(reg, h, f"/resume {target.stem[:8]}")

        assert len(h.session_choices) == 1
        assert env.conv.messages[0].content[0].text == "旧会话"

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
