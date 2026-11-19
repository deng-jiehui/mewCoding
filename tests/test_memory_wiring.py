"""T4 接线验证：索引重读注入、后台更新不阻塞、配置开关、resume 链路。"""

import asyncio

import pytest

from mewcode.config import Config, load_config
from mewcode.conversation import Conversation
from mewcode.memory.notes import NoteStore
from mewcode.memory.session import SessionStore
from mewcode.providers.base import Done, Provider, TextDelta
from mewcode.errors import ProviderError


class FakeProvider(Provider):
    def __init__(self, scripts):
        self.scripts = list(scripts)
        self.calls = 0

    async def stream(self, messages, *, system=None, tools=None):
        self.calls += 1
        for ev in self.scripts.pop(0) if self.scripts else [Done("x", None)]:
            if isinstance(ev, BaseException):
                raise ev
            yield ev


def write_note(store, name="偏好"):
    store._apply([{
        "op": "write", "scope": "user", "type": "user",
        "name": name, "desc": "d", "body": "b",
    }])


class TestIndexFreshness:
    def test_index_reread_each_call(self, tmp_path):
        """先写笔记 → 下次 index_text 立即含新条目（模拟每次 ask 重读）。"""
        s = NoteStore(tmp_path / "p", tmp_path / "h")
        assert s.index_text("user") == ""
        write_note(s)
        assert "偏好" in s.index_text("user")


@pytest.mark.asyncio
class TestBackgroundUpdate:
    async def test_task_completes(self, tmp_path):
        """模拟 app 的 fire-and-forget：task 完成后笔记落盘。"""
        s = NoteStore(tmp_path / "p", tmp_path / "h")
        provider = FakeProvider([[
            TextDelta(
                '[{"op":"write","scope":"user","type":"user",'
                '"name":"X","desc":"d","body":"b"}]'
            ),
            Done("x", None),
        ]])
        task = asyncio.create_task(s.update(provider, "u", "a"))
        await task  # fire-and-forget 语义，这里等它完成验证
        assert (s._dirs["user"] / "user_x.md").exists()

    async def test_provider_error_no_crash(self, tmp_path):
        s = NoteStore(tmp_path / "p", tmp_path / "h")
        provider = FakeProvider([[ProviderError("挂")]])
        assert await s.update(provider, "u", "a") == 0


class TestConfig:
    def test_defaults_on(self, tmp_path):
        cfg_file = tmp_path / "c.yaml"
        cfg_file.write_text(
            "protocol: openai\nmodel: m\nbase_url: http://x\napi_key: k\n",
            encoding="utf-8",
        )
        cfg = load_config(cfg_file)
        assert cfg.memory_enabled and cfg.session_persist

    def test_explicit_off(self, tmp_path):
        cfg_file = tmp_path / "c.yaml"
        cfg_file.write_text(
            "protocol: openai\nmodel: m\nbase_url: http://x\napi_key: k\n"
            "memory_enabled: false\nsession_persist: false\n",
            encoding="utf-8",
        )
        cfg = load_config(cfg_file)
        assert not cfg.memory_enabled and not cfg.session_persist


class TestResumeFlow:
    def test_session_file_written(self, tmp_path):
        """listener 挂上后消息自动落盘。"""
        store = SessionStore(tmp_path)
        conv = Conversation()
        store.bind(conv)
        store.new_session()
        conv.listener = store
        conv.add("user", "落盘验证")
        metas = store.list_sessions()
        assert len(metas) == 1 and metas[0].msg_count == 1

    def test_clear_starts_new_file(self, tmp_path):
        """/clear 语义：换新文件，旧文件保留可 resume。"""
        store = SessionStore(tmp_path)
        conv = Conversation()
        store.bind(conv)
        store.new_session()
        conv.listener = store
        conv.add("user", "旧会话")
        f1 = store._file
        store.new_session()   # /clear 路径
        conv.clear()
        assert store._file != f1
        assert f1.exists()
        msgs, _, _ = store.load(store.session_id)
        assert msgs == []  # 新文件无内容
