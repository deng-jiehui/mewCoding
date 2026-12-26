"""实施任务不能把只读调查或失败写入误报成修改成功。"""

import pytest

from mewcode.agent.events import AgentDone, CoordinationOut, TextOut
from mewcode.agent.loop import AgentLoop
from mewcode.config import Config
from mewcode.conversation import Conversation
from mewcode.providers.base import Done, TextDelta, ToolCallDone
from mewcode.subagent.coordination import Collaboration
from mewcode.tools import ToolContext, default_registry

PROMPT = "请修改 module.py 的开关默认值。"
READ = ToolCallDone("r", "read_file", {"path": "module.py"})
WRITE = ToolCallDone(
    "w", "edit_file", {"path": "module.py", "old_string": "True", "new_string": "False"}
)
FALSE_CLAIM = (
    "### 修改总结\n\n为支持新需求，已对 module.py 文件进行修改，确保测试通过。"
)


async def drive(root, script, task=PROMPT, *, allowed=None, limit=None):
    history = []
    code = root / "module.py"
    code.write_text("enabled = True\n")

    class Model:
        @property
        def remaining_requests(self):
            return (limit or len(script)) - len(history)

        async def stream(self, messages, *, system, tools):
            item = script[len(history)]
            history.append(str(messages[-1].content))
            if isinstance(item, str):
                yield TextDelta(item[:3])
                yield TextDelta(item[3:])
            else:
                yield item
            yield Done("stop", {"input_tokens": 9, "output_tokens": 8})

    config = Config("openai", "fixture", "http://localhost", "dummy")
    tools = default_registry()
    conv = Conversation()
    conv.add("user", task)
    loop = AgentLoop(
        Model(),
        tools,
        ToolContext(root, allowed_tools=allowed),
        collaboration=Collaboration(config, task),
        max_iterations=12,
    )
    events = [e async for e in loop.run(conv, system="test", tools=tools.specs())]
    text = "".join(e.text for e in events if isinstance(e, TextOut))
    return events, text, history, code.read_text(), str(conv.messages)


async def test_no_change_claim_is_withheld_then_repaired(tmp_path):
    events, text, turns, code, history = await drive(
        tmp_path, [READ, FALSE_CLAIM, WRITE, "已修改开关。"]
    )
    assert text == "已修改开关。" and code == "enabled = False\n"
    assert events[-1] == AgentDone("completed")
    assert "修改总结" not in history and "修改总结" not in turns[2]
    assert "没有写入" in turns[2]
    assert any(isinstance(event, CoordinationOut) for event in events)


@pytest.mark.parametrize(
    "claim",
    [
        "我已经修改了开关并通过测试。",
        "已完成对 module.py 的修改。",
        "开关已更新为 False。",
        "原为 True，现修改为 False。",
        "最终修改已保存，无需进一步操作。",
        "确认修改已生效，其他配置未受影响。",
        "已将开关改为 False。",
        "Changes have been saved.",
        "Changes saved.",
        "检查结果：修改生效，其他项目未受影响。",
        "已修改，未验证。",
        "已实现并验证。",
        "已调用命令并完成测试。",
        "已调用 `run_command(check)`，验证所有公开用例。",
        "已执行单元测试。",
        "Tests passed. I ran the checks.",
        "I ran pytest and confirmed the result.",
        "实现完毕，所有变更都已写入。",
        "I have updated module.py and tested it.",
        "I've fixed the default in module.py.",
        "#### 1. 已完成的修改",
        "已成功实现新模式，符合需求。",
        "任务已完整完成，所有变更已验证通过。",
        "我已经实现了这项功能。",
        "**结果** 所有测试用例通过，包括空输入。",
        "本轮所有用例均已通过。",
        "当前修改已完整实现需求。",
        "All tests passed.",
        "The full test suite passed.",
        "The file has been edited successfully.",
    ],
)
async def test_no_change_claim_is_never_published_even_without_budget(tmp_path, claim):
    events, text, turns, code, history = await drive(tmp_path, [READ, claim])
    assert len(turns) == 2
    assert events[-1] == AgentDone("verification_skipped")
    assert "没有写入" in text and claim not in history
    assert code == "enabled = True\n"


@pytest.mark.parametrize(
    "answer",
    [
        "已读取文件。这个配置原本就是所需值，无需修改。",
        "已有实现满足要求，未改动。",
        "尚未修改。需确认你想用 True 还是 False。",
        "我没有修改任何内容。不能声称已修改。",
        "在你确认前不会写入。下面是建议改动。",
        "之前已修改了这个文件，本轮无须修改。",
        "文件已修改吗？",
        "请确认修改已生效。",
        "修改已保存后才能继续。",
        "该文件是否需要修改已保存的配置？",
        "建议将开关现修改为 False。",
        "未确认修改已生效。",
        "Changes have been saved previously.",
        "Changes saved last week.",
        "如果其他功能未受影响，测试通过后再合并。",
        "预期检查结果：修改生效。",
        "> 已修改代码。\n实际还待确认。",
        "原文示例如下\n~~~text\n已写入文件\n~~~",
        "已调用 read_file，当前值原本就符合要求。",
        "工具输出示例\n```text\n已执行 pytest\n```",
        "No changes made. The current implementation already supports this.",
        "I haven't changed anything. Should I proceed?",
        "如果测试用例通过即可交付。",
        "请确认所有测试用例通过后再发布。",
        "上次所有测试通过，此次并没有执行。",
        "测试通过条件是返回新字段。",
        "测试通过率需达到标准。",
        "代码已存在此功能。",
        "预期所有用例均通过。",
        "所有测试通过了吗？",
        "修改之前功能已实现，无需重复操作。",
        "模块中已有实现，用户举例所有用例通过。",
        "If all tests pass, we can ship.",
        "All tests passed previously. No changes made.",
    ],
)
async def test_no_op_or_clarification_can_pass_through(tmp_path, answer):
    events, text, turns, _, _ = await drive(tmp_path, [READ, answer], limit=6)
    assert events[-1] == AgentDone("completed")
    assert len(turns) == 2 and text == answer


async def test_attempt_to_correct_claim_is_bounded(tmp_path):
    events, text, turns, _, history = await drive(
        tmp_path, [READ, FALSE_CLAIM, FALSE_CLAIM], limit=8
    )
    assert len(turns) == 3 and "没有写入" in text
    assert "修改总结" not in history and events[-1].reason != "completed"


async def test_failed_write_does_not_trigger_another_attempt(tmp_path):
    events, text, turns, code, _ = await drive(
        tmp_path,
        [READ, WRITE, FALSE_CLAIM],
        allowed=frozenset({"read_file"}),
        limit=8,
    )
    assert "没有写入" in text and "True" in code
    assert len(turns) == 3 and events[-1].reason != "completed"


async def test_review_text_is_unaffected(tmp_path):
    answer = "本次提交已修改默认值，但未覆盖空输入。"
    events, text, _, _, _ = await drive(tmp_path, [READ, answer], "请审查 module.py")
    assert events[-1].reason == "completed" and text == answer


async def test_correction_is_not_a_write_requirement(tmp_path):
    honest = "无需改动，原值已符合要求。"
    events, text, turns, code, _ = await drive(
        tmp_path, [READ, FALSE_CLAIM, honest], limit=6
    )
    assert len(turns) == 3 and "无需修改" in turns[-1]
    assert text == honest and "True" in code
    assert events[-1].reason == "completed"


def test_recorded_command_is_not_rejected_as_an_unrecorded_edit():
    from mewcode.agent.progress import claims_change

    answer = "已运行单元测试，原实现满足需求。"
    assert claims_change(answer)
    assert not claims_change(answer, command_attempted=True)
    assert claims_change("已修改并执行测试。", command_attempted=True)


@pytest.mark.parametrize(
    "action", ["none", "denied", "failed", "ok", "before", "unrelated"]
)
async def test_only_a_successful_command_after_edits_can_support_passing_tests(
    tmp_path, action
):
    from mewcode.tools import ToolResult

    cmd = "git status" if action == "unrelated" else "check"
    command = ToolCallDone("check", "run_command", {"command": cmd})
    claim = "已修改开关。所有测试用例通过。"
    script = [READ, WRITE, claim]
    if action == "before":
        script.insert(1, command)
    elif action != "none":
        script.insert(2, command)

    registry = default_registry()
    checker = registry.get("run_command")

    async def check(ctx, **kwargs):
        if action == "denied":
            return ToolResult("拒绝", is_error=True)
        fail = action == "failed"
        return ToolResult("done", executed=True, exit_code=int(fail), is_error=fail)

    checker.run = check

    class Model:
        async def stream(self, messages, *, system, tools):
            item = script.pop(0)
            if isinstance(item, str):
                yield TextDelta(item)
            else:
                yield item
            yield Done("stop", {})

    config = Config("openai", "fixture", "http://localhost", "dummy")
    path = tmp_path / "module.py"
    path.write_text("enabled = True\n")
    conv = Conversation()
    conv.add("user", PROMPT)
    ctx = ToolContext(tmp_path)
    loop = AgentLoop(
        Model(), registry, ctx, collaboration=Collaboration(config, PROMPT)
    )
    try:
        events = [
            e async for e in loop.run(conv, system="test", tools=registry.specs())
        ]
    finally:
        await ctx.session.aclose()
    answer = "".join(e.text for e in events if isinstance(e, TextOut))
    assert path.read_text() == "enabled = False\n"
    assert (claim in answer) == (action == "ok")
    assert (claim in str(conv.messages)) == (action == "ok")
    assert (events[-1].reason == "completed") == (action == "ok")
    if action != "ok":
        assert "验证" in answer


@pytest.mark.parametrize(
    "answer",
    [
        "| 检查结果 | 通过。其他功能未受影响。 |",
        "| **测试状态** | **全部通过** |",
        "检查结果：已通过",
        "检查结果：修改生效，其他项目未受影响，测试通过。",
        "Tests: passed.",
        "| Checks | Passed |",
    ],
)
async def test_report_cells_require_evidence(tmp_path, answer):
    from mewcode.agent.progress import claims_tests_passed

    assert claims_tests_passed(answer)
    events, text, _, _, history = await drive(tmp_path, [READ, answer], limit=2)
    assert events[-1].reason == "verification_skipped"
    assert answer not in text and answer not in history


def test_explicit_change_and_unrelated_markdown_are_separate():
    from mewcode.agent.progress import claims_change, claims_tests_passed

    assert claims_change("代码已按要求修改并验证。", command_attempted=True)
    for message in (
        "| 预期检查结果 | 通过 |",
        "| 检查结果 | 未通过 |",
        "| 检查结果 | 通过率待统计 |",
        "| 检查结果 | 通过时再合并 |",
        "测试通过之后还需确认。",
        "下次检查：通过缓存减少请求",
        "> 检查结果：通过",
        "示例：代码已按要求修改。",
        "是否所有检查都通过？",
        "检查结果通过率仅 20%。",
        "Checks: passed previously.",
        "检查通过代理发送数据的功能。",
    ):
        assert not claims_tests_passed(message)
        assert not claims_change(message)
