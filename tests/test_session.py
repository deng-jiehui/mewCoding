"""会话存档测试：行协议往返、坏行/悬空修复、compact 标记、meta 扫描、GC。"""

import json
import os
import time

import pytest

from mewcode.conversation import Conversation
from mewcode.memory.session import SessionStore, truncate_dangling as _truncate_dangling
from mewcode.providers.base import (
    Message,
    ReminderBlock,
    TextBlock,
    ToolCallDone,
    ToolResultBlock,
    ToolUseBlock,
)


def make_store(tmp_path, conv=None):
    conv = conv or Conversation()
    s = SessionStore(tmp_path)
    s.bind(conv)
    s.new_session()
    conv.listener = s
    return s, conv


class TestRoundtrip:
    def test_message_lines(self, tmp_path):
        s, conv = make_store(tmp_path)
        conv.add("user", "你好")
        conv.add_assistant("看下", [ToolCallDone("c1", "read_file", {"p": "a"})])
        conv.add_tool_results([ToolResultBlock("c1", "文件内容", False)])
        conv.add("user", [ReminderBlock("边界提醒")])
        msgs, path, warns = s.load("1")
        assert len(msgs) == 4 and not warns
        assert msgs[0].content[0].text == "你好"
        assert msgs[1].content[1].name == "read_file"
        assert msgs[2].content[0].content == "文件内容"
        assert isinstance(msgs[3].content[0], ReminderBlock)

    def test_id_format_unique(self, tmp_path):
        s, _ = make_store(tmp_path)
        id1 = s.session_id
        s.new_session()
        id2 = s.session_id
        assert id1 != id2
        assert len(id1.split("-")) == 3 and len(id1.split("-")[-1]) == 4


class TestRepair:
    def test_bad_line_skipped(self, tmp_path):
        s, conv = make_store(tmp_path)
        conv.add("user", "好行")
        with s._file.open("a", encoding="utf-8") as f:
            f.write("{broken json\n")
        conv.add("user", "也好")
        msgs, _, warns = s.load("1")
        assert len(msgs) == 2 and warns == ["跳过坏行 1 条"]

    def test_dangling_tool_use_truncated(self, tmp_path):
        s, conv = make_store(tmp_path)
        conv.add("user", "go")
        # assistant 带 tool_use 但无 tool_result（模拟崩溃断在半路）
        conv.add_assistant("", [ToolCallDone("c1", "read_file", {})])
        msgs, _, warns = s.load("1")
        assert len(msgs) == 1 and "已截断" in warns[0]

    def test_truncate_helper(self):
        msgs = [
            Message("user", "a"),
            Message("assistant", [ToolUseBlock("c1", "t", {})]),
            Message("user", [ToolResultBlock("c1", "r")]),
            Message("assistant", [ToolUseBlock("c2", "t", {})]),  # 悬空
        ]
        kept, cut = _truncate_dangling(msgs)
        assert cut and len(kept) == 3


class TestCompactMarker:
    def test_rebuilt_uses_marker(self, tmp_path):
        s, conv = make_store(tmp_path)
        conv.add("user", "旧一")
        conv.add("user", "旧二")
        conv.replace_range(0, 2, [Message("user", "摘要")])
        conv.add("user", "新三")
        msgs, _, _ = s.load("1")
        # compact 标记后只有 摘要+新三，旧 m 行不回魂
        assert [m.content[0].text for m in msgs] == ["摘要", "新三"]

    def test_search_and_restore_after_compaction(self, tmp_path):
        store, conv = make_store(tmp_path)
        original = store.session_id
        conv.add("user", "初始标题")
        conv.add("assistant", "Earlier answer")
        conv.replace_range(0, 2, [Message("user", "摘要")])
        conv.add("user", "继续对话")
        for index in range(21):
            store.new_session()
            conv.add("user", f"另一会话 {index}")
        assert original not in {item.id for item in store.list_sessions()}
        reopened = SessionStore(tmp_path)
        assert [row.id for row in reopened.list_sessions(query="earlier answer")] == [original]
        saved = reopened.read_history(original)
        assert [message.content[0].text for message in saved.messages] == ["摘要", "继续对话"]
        assert [message.content[0].text for message in saved.transcript] == ["初始标题", "Earlier answer", "继续对话"]
        reopened.select(original)
        reopened.message_added(Message("assistant", "已恢复"))
        reopened.display_message(Message("assistant", "已中断的回复"))
        updated = reopened.read_history(original)
        assert updated.messages[-1].content[0].text == "已恢复"
        assert updated.transcript[-1].content[0].text == "已中断的回复"


class TestMeta:
    def test_list_order_and_title(self, tmp_path):
        s, conv = make_store(tmp_path)
        conv.add("user", "第一条会话标题")
        f1 = s._file
        s.new_session()
        conv2 = Conversation(listener=s)
        s.bind(conv2)
        conv2.add("user", "第二条")
        metas = s.list_sessions()
        assert len(metas) == 2
        assert metas[0].title == "第二条"  # mtime 新→旧
        assert metas[0].msg_count == 1

    def test_manage_existing_legacy_session(self, tmp_path):
        store, conv = make_store(tmp_path)
        ident = store.session_id
        conv.add("user", "旧会话")
        with store._file.open("a", encoding="utf-8") as file:
            file.write('{"t":"compact"}\n{"t":"m","role":"user","content":[{"type":"text","text":"旧版本摘要"}]}\n')
        store.update(ident, title="会议记录", archived=True)
        assert not store.list_sessions()
        assert store.list_sessions(query="会议", archived=True)[0].title == "会议记录"
        assert store.read_history(ident).messages[0].content[0].text == "旧版本摘要"
        store.update(ident, archived=False)
        assert store.list_sessions()[0].id == ident
        store.delete(ident)
        assert not store.list_sessions()
        with pytest.raises(ValueError):
            store.read_history("../outside")


class TestGc:
    def test_old_deleted_recent_kept(self, tmp_path):
        s, _ = make_store(tmp_path)
        old = s._dir / "20000101-000000-aaaa.jsonl"
        old.write_text("{}\n", encoding="utf-8")
        old_time = time.time() - 31 * 86400
        os.utime(old, (old_time, old_time))
        n = s.gc()
        assert n == 1 and not old.exists()
        assert s._file.exists()


class TestLoad:
    def test_load_by_prefix(self, tmp_path):
        s, conv = make_store(tmp_path)
        conv.add("user", "x")
        prefix = s.session_id[:8]
        assert s.load(prefix) is not None

    def test_load_missing(self, tmp_path):
        s, _ = make_store(tmp_path)
        assert s.load("999") is None
        assert s.load("nonexist") is None
