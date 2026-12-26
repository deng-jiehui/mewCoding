"""小窗口长任务的上下文预算、原始目标和文件恢复边界。"""

import pytest

from mewcode.agent.loop import AgentLoop
from mewcode.compaction import Compactor
from mewcode.conversation import Conversation
from mewcode.permission.engine import PermissionEngine
from mewcode.providers.base import (
    Done,
    Message,
    TextDelta,
    ToolCallDone,
    ToolResultBlock,
)
from mewcode.tools import ToolContext, default_registry
from mewcode.turn import TurnState


class Model:
    def __init__(self, remaining=10):
        self.remaining_requests = remaining
        self.main = []
        self.summaries = []

    async def stream(self, messages, *, system, tools):
        if system == "system":
            self.main.extend(messages)
            yield TextDelta("收到")
        else:
            self.summaries.extend(messages)
            yield TextDelta("<summary>先前调查结束。</summary>")
        yield Done("stop", {})


def dialogue(*, failed=False, path="code.py", standalone=False):
    conv = Conversation()
    conv.add("user", "当前明确目标必须保留")
    conv.add_assistant(
        "", [ToolCallDone("file", "read_file", {"path": path, "offset": 2, "limit": 1})]
    )
    if not standalone:
        conv.add_tool_results([ToolResultBlock("file", "原结果", is_error=failed)])
    for i in range(9):
        conv.add_assistant(
            "", [ToolCallDone(str(i), "find_files", {"pattern": "*.py"})]
        )
        conv.add_tool_results([ToolResultBlock(str(i), "a" * 5200)])
    return conv


async def drive(root, model, conv, *, deny=False, tools=True, used=22000):
    comp = Compactor(root, "openai", 24576, 2304)
    comp.estimator.observe({"input_tokens": used}, len(conv.messages))
    ctx = ToolContext(root, turn=TurnState())
    if deny:
        ctx.permission = PermissionEngine(root, mode="strict")
    registry = default_registry()
    loop = AgentLoop(model, registry, ctx, compactor=comp)
    try:
        async for _ in loop.run(
            conv, system="system", tools=registry.specs() if tools else []
        ):
            pass
    finally:
        await ctx.session.aclose()
    return ctx


async def test_small_window_does_not_compress_at_half_full(tmp_path):
    model = Model()
    await drive(tmp_path, model, dialogue(), used=11000)
    assert not model.summaries
    assert model.main[0].content == "当前明确目标必须保留"


@pytest.mark.parametrize(
    "condition", ["allowed", "failed", "denied", "unpaired", "disabled"]
)
async def test_restore_checks_previous_success_and_current_access(tmp_path, condition):
    path = tmp_path / "code.py"
    path.write_text("outside-first\nfresh-middle\noutside-last\n", encoding="utf8")
    conv = dialogue(
        path=str(path), failed=condition == "failed", standalone=condition == "unpaired"
    )
    model = Model()
    ctx = await drive(
        tmp_path, model, conv, deny=condition == "denied", tools=condition != "disabled"
    )
    assert model.summaries
    text = str(model.main)
    assert ("fresh-middle" in text) == (condition == "allowed")
    assert "outside-first" not in text and "outside-last" not in text
    assert "当前明确目标必须保留" in text
    assert not ctx.read_spans


async def test_relative_reads_resolve_inside_workspace_only(tmp_path, monkeypatch):
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "code.py").write_text("a\nPROJECT\nc", encoding="utf8")
    (tmp_path / "code.py").write_text("a\nWRONG_DIRECTORY\nc", encoding="utf8")
    monkeypatch.chdir(tmp_path)
    model = Model()
    await drive(sub, model, dialogue())
    assert "WRONG_DIRECTORY" not in str(model.main)
    assert "PROJECT" in str(model.main)


async def test_final_requests_go_to_lead_and_snip_keeps_current_instruction(tmp_path):
    model = Model(2)
    await drive(tmp_path, model, dialogue())
    assert not model.summaries
    assert "当前明确目标必须保留" in str(model.main)
    assert "未生成摘要" in str(model.main)
    assert len(model.main) < 20


async def test_no_live_policy_means_no_silent_disk_access(tmp_path):
    path = tmp_path / "only.py"
    path.write_text("DO_NOT_READ", encoding="utf8")
    comp = Compactor(tmp_path, "openai", 24576, 2304)
    conv = dialogue(path=str(path))
    comp.estimator.observe({"input_tokens": 23000}, len(conv.messages))
    messages, _ = await comp.before_request(conv, Model(), manual=True)
    assert "DO_NOT_READ" not in str(messages)
    assert all(isinstance(m, Message) for m in messages)


async def test_next_compaction_includes_earlier_summary_not_temporary_tool_notes(
    tmp_path,
):
    from mewcode.providers.base import ReminderBlock

    conv = dialogue()
    comp = Compactor(tmp_path, "openai", 24576, 2304)
    comp.estimator.observe({"input_tokens": 22000}, len(conv.messages))
    await comp.before_request(conv, Model())
    conv.add("user", [ReminderBlock("临时评审意见不应复活")])
    for i in range(8):
        conv.add_assistant(
            "", [ToolCallDone(str(i), "find_files", {"pattern": "*.py"})]
        )
        conv.add_tool_results([ToolResultBlock(str(i), "a" * 5200)])
    comp.estimator.observe({"input_tokens": 22000}, len(conv.messages))
    model = Model()
    await comp.before_request(conv, model)
    assert "先前调查结束" in str(model.summaries)
    assert "临时评审意见不应复活" not in str(model.summaries)
    assert str(conv.messages).count("当前明确目标必须保留") == 1


async def test_truncated_digest_cannot_become_a_valid_task_boundary(tmp_path):
    class Partial(Model):
        async def stream(self, messages, *, system, tools):
            if system == "system":
                self.main.extend(messages)
                yield Done("stop", {})
            else:
                yield TextDelta("已部分完成的摘要")
                yield Done("length", {})

    model = Partial()
    await drive(tmp_path, model, dialogue())
    assert "未生成摘要" in str(model.main)
    assert "已部分完成的摘要" not in str(model.main)


def test_unclosed_draft_is_not_saved_as_the_final_summary():
    from mewcode.compaction.summarize import _summary_text

    assert _summary_text(["<analysis>未完成的草稿"]) is None
    assert _summary_text(["<think>未完成的草稿"]) is None


def test_summary_tags_inside_a_draft_or_an_unclosed_summary_are_not_trusted():
    from mewcode.compaction.summarize import _summary_text

    assert _summary_text(["<summary>缺了结尾"]) is None
    assert (
        _summary_text(
            ["<think><summary>猜测</summary></think>", "<summary>事实</summary>"]
        )
        == "事实"
    )


async def test_file_restore_budget_includes_json_escaping(tmp_path):
    from mewcode.compaction.summarize import Summarizer

    async def restore(_args):
        return "sample" + "<\t" * 9000

    msg = await Summarizer(tmp_path)._files_message(dialogue().messages, restore, 3000)
    assert "sample" in msg.content[0].text
    assert len(msg.content[0].text) <= 1000
    assert "节选，需重新读取原文" in msg.content[0].text


async def test_overflow_overrides_local_estimate_and_shrinks_second_request(tmp_path):
    from mewcode.errors import ProviderError

    class Overflow(Model):
        async def stream(self, messages, *, system, tools):
            if system == "system" and not self.main:
                self.main.append(list(messages))
                raise ProviderError("maximum context length")
            if system == "system":
                self.main.append(list(messages))
                yield Done("stop", {})
            else:
                yield TextDelta("<summary>调查结束</summary>")
                yield Done("stop", {})

    model = Overflow()
    conv = dialogue()
    for message in conv.messages:
        if isinstance(message.content, list):
            for block in message.content:
                if isinstance(block, ToolResultBlock):
                    block.content = "z" * 850
    await drive(tmp_path, model, conv, used=9000)
    assert len(model.main) == 2
    assert len(str(model.main[0])) > len(str(model.main[1]))
    assert "当前明确目标必须保留" in str(model.main[1])


async def test_digest_stream_must_end_normally(tmp_path):
    class Interrupted(Model):
        async def stream(self, messages, *, system, tools):
            if system == "system":
                self.main.extend(messages)
                yield Done("stop", {})
            else:
                yield TextDelta("网络中断前的半句话")

    model = Interrupted()
    await drive(tmp_path, model, dialogue())
    assert "未生成摘要" in str(model.main)
    assert "网络中断前" not in str(model.main)


@pytest.mark.parametrize("hide", ["summary", "offload", "keep"])
async def test_line_edit_needs_the_direct_read_to_remain_visible(tmp_path, hide):
    class Pressure:
        def observe_usage(self, usage, count):
            pass

        async def before_request(self, conv, provider, **kwargs):
            msgs = conv.messages
            if len(msgs) >= 5 and hide == "summary":
                msgs = [msgs[0], *msgs[3:]]
            if len(msgs) >= 5 and hide == "offload":
                msgs[2] = Message("user", [ToolResultBlock("a", "[工具结果已存盘]")])
            return msgs, []

    class Writer:
        def __init__(self):
            self.step = 0

        async def stream(self, messages, *, system, tools):
            self.step += 1
            if self.step < 3:
                key = "a" if self.step == 1 else "b"
                yield ToolCallDone(key, "read_file", {"path": key + ".py"})
            elif self.step == 3:
                for key in "ab":
                    yield ToolCallDone(
                        "write-" + key,
                        "edit_file",
                        {
                            "path": key + ".py",
                            "start_line": 1,
                            "end_line": 1,
                            "new_string": "value = 2",
                        },
                    )
            yield Done("stop", {})

    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    for p in (a, b):
        p.write_text("value = 1\n", encoding="utf-8")
    ctx = ToolContext(tmp_path)
    conv = Conversation()
    conv.add("user", "请修改两个文件")
    tools = default_registry()
    loop = AgentLoop(Writer(), tools, ctx, compactor=Pressure())
    try:
        async for _ in loop.run(conv, system="system", tools=tools.specs()):
            pass
    finally:
        await ctx.session.aclose()
    assert (a.read_text() == "value = 2\n") == (hide == "keep")
    assert b.read_text() == "value = 2\n"
