"""仅为已经证明支持原生工具的本地推理服务启用结构化行动选择。"""

import json

import httpx
import pytest

from mewcode.config import Config
from mewcode.errors import ProviderError
from mewcode.providers.base import Done, Message, TextDelta, ToolCallDone, ToolSpec
from mewcode.providers.openai import OpenAIProvider

READ = ToolSpec("read_file", "读取", {"type": "object"})
EDIT = ToolSpec("edit_file", "编辑", {"type": "object"})
URL = "http://127.0.0.1:1234/v1"


def frame(actions):
    calls = [
        {
            "index": index,
            "id": str(index),
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }
        for index, (name, args) in enumerate(actions)
    ]
    data = {
        "choices": [{"delta": {"tool_calls": calls}, "finish_reason": "tool_calls"}]
    }
    return f"data: {json.dumps(data)}\n\ndata: [DONE]\n\n".encode()


async def execute(turns, url=URL, server="llama.cpp", catalog=None):
    from mewcode.providers.base import ActionTools

    calls = []
    results = []

    def handle(req):
        calls.append(json.loads(req.read()))
        return httpx.Response(
            200,
            content=frame(turns[len(calls) - 1]),
            headers={"server": server},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        provider = OpenAIProvider(Config("openai", "m", url, "x"), client)
        for _ in turns:
            stream = provider.stream(
                [Message("user", "修复问题")],
                tools=ActionTools(catalog or [READ, EDIT]),
            )
            results.append([event async for event in stream])
    return calls, results


@pytest.mark.parametrize(
    "url,server,strong",
    [
        (URL, "llama.cpp", True),
        ("http://[::1]:1212/v1", "llama.cpp", True),
        ("http://localhost:8080/v1", "llama.cpp", True),
        ("https://some.example/v1", "llama.cpp", False),
        ("https://localhost.example/v1", "llama.cpp", False),
        (URL, "another api", False),
    ],
)
async def test_server_and_successful_native_tool_required(url, server, strong):
    turn = [("read_file", {"path": "a.py"})]
    bodies, results = await execute([turn, turn], url, server)
    assert "tool_choice" not in bodies[0]
    assert [t["function"]["name"] for t in bodies[0]["tools"]] == [
        "read_file",
        "edit_file",
    ]
    assert (bodies[1].get("tool_choice") == "required") == strong
    names = [t["function"]["name"] for t in bodies[1]["tools"]]
    assert ("respond_to_user" in names) == strong
    assert results[1][0] == ToolCallDone("0", "read_file", {"path": "a.py"})
    assert isinstance(results[1][-1], Done)


async def test_no_action_path_is_a_reply_not_a_tool_or_permission():
    answer = "缺少输入，未更改文件"
    turns = [
        [("read_file", {"path": "a.py"})],
        [("respond_to_user", {"message": answer})],
    ]
    _, events = await execute(turns)
    assert events[1][0] == TextDelta(answer)
    assert not any(isinstance(event, ToolCallDone) for event in events[1])
    _, other = await execute(turns[::-1])
    assert other[0][0].name == "respond_to_user"


async def test_ambiguous_action_cannot_also_finish_or_shadow_real_tool():
    turns = [
        [("read_file", {"path": "a.py"})],
        [("respond_to_user", {"message": "done"}), ("edit_file", {})],
    ]
    with pytest.raises(ProviderError, match="回复"):
        await execute(turns)
    actual = ToolSpec("respond_to_user", "原有工具", {"type": "object"})
    bodies, events = await execute(turns, catalog=[READ, EDIT, actual])
    assert "tool_choice" not in bodies[1]
    assert isinstance(events[1][0], ToolCallDone)


def test_progress_requests_a_decision_only_when_actionable():
    from mewcode.agent.progress import TurnProgress

    state = TurnProgress()
    assert not state.needs_action(True, 4)
    state.read_rounds = 2
    assert state.needs_action(True, 4)
    assert not state.needs_action(False, 4)
    assert not state.needs_action(True, 1)
    state.failed = {"read_file"}
    assert not state.needs_action(True, 4)
    state.failed.clear()
    state.read_rounds = 0
    assert state.needs_action(True, 3, repairing=True)
    assert not state.needs_action(False, 3, repairing=True)


def test_only_executed_failed_commands_trigger_a_repair_choice():
    from mewcode.agent.progress import TurnProgress
    from mewcode.tools import ToolResult

    state = TurnProgress()
    command = ToolCallDone("c", "run_command", {"command": "test"})
    state.observe([command], {"c": ToolResult("denied", is_error=True)})
    assert not state.needs_action(True, 3)
    state.observe(
        [command],
        {"c": ToolResult("failed", exit_code=1, executed=True, is_error=True)},
    )
    assert state.needs_action(True, 3)
    assert not state.needs_action(True, 1)
    assert not state.needs_action(False, 3)
    state.observe([command], {"c": ToolResult("ok", executed=True, exit_code=0)})
    assert not state.needs_action(True, 3)


@pytest.mark.parametrize(
    "enable,read_only,expected",
    [(True, False, True), (False, False, False), (True, True, False)],
)
async def test_action_choice_through_real_loop_and_read_only_guard(
    tmp_path, enable, read_only, expected
):
    from mewcode.agent.events import TextOut
    from mewcode.agent.loop import AgentLoop
    from mewcode.config import CollaborationConfig
    from mewcode.conversation import Conversation
    from mewcode.subagent.coordination import Collaboration
    from mewcode.tools import ToolContext, default_registry

    requests = []

    def handler(req):
        body = json.loads(req.read())
        requests.append(body)
        n = len(requests)
        if n <= 2:
            data = frame([("read_file", {"path": "sample.py"})])
        elif n == 3 and expected:
            data = frame([("respond_to_user", {"message": "需要更多信息"})])
        else:
            data = (
                'data: {"choices":[{"delta":{"content":"结束"},"finish_reason":"stop"}]}'
                "\n\ndata: [DONE]\n\n"
            ).encode()
        return httpx.Response(200, content=data, headers={"server": "llama.cpp"})

    (tmp_path / "sample.py").write_text("before")
    cfg = Config(
        "openai",
        "m",
        URL,
        "k",
        collaboration=CollaborationConfig(local_action_choice=enable),
    )
    ctx = ToolContext(tmp_path, allow_read_only=read_only)
    registry = default_registry()
    conv = Conversation()
    task = "修复 sample.py"
    conv.add("user", task)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        loop = AgentLoop(
            OpenAIProvider(cfg, client),
            registry,
            ctx,
            collaboration=Collaboration(cfg, task),
        )
        try:
            events = [
                event
                async for event in loop.run(conv, system="lead", tools=registry.specs())
            ]
        finally:
            await ctx.session.aclose()
    assert len(requests) == 3
    assert ("tool_choice" in requests[-1]) == expected

    def edit_schema(item):
        return next(
            tool["function"]["parameters"]
            for tool in item["tools"]
            if tool["function"]["name"] == "edit_file"
        )

    basic = edit_schema(requests[0])
    assert set(basic["required"]) == {"path", "new_string"}
    assert "old_string" in basic["properties"]
    if expected:
        current = edit_schema(requests[-1])
        assert current["required"] == ["path", "start_line", "end_line", "new_string"]
        assert current["properties"]["start_line"]["minimum"] == 1
        assert "old_string" not in current["properties"]
    else:
        assert edit_schema(requests[-1]) == basic
    assert (tmp_path / "sample.py").read_text() == "before"
    assert "respond_to_user" not in str(conv.messages)
    assert [event.text for event in events if isinstance(event, TextOut)] == [
        "需要更多信息" if expected else "结束"
    ]


def test_edit_choice_never_guesses_missing_old_text_or_reuses_another_turn(tmp_path):
    from mewcode.tools import ToolContext, default_registry
    from mewcode.tools.spans import ReadSpan
    from mewcode.turn import TurnState

    ctx = ToolContext(tmp_path, turn=TurnState())
    editor = default_registry().get("edit_file")

    def required():
        parameters = editor.action_spec(ctx).parameters
        assert parameters.get("additionalProperties") is False
        return parameters["required"]

    assert required() == ["path", "old_string", "new_string"]
    ctx.read_spans[tmp_path / "example"] = ReadSpan.record("other", b"a\n", 1, 1)
    assert required() == ["path", "old_string", "new_string"]
    ctx.read_spans[tmp_path / "example"] = ReadSpan.record(ctx.turn.id, b"a\n", 1, 1)
    assert required() == ["path", "start_line", "end_line", "new_string"]
    assert "old_string" in editor.spec().parameters["properties"]


async def test_choice_does_not_convert_incomplete_edit_to_full_write(tmp_path):
    from mewcode.tools import ToolContext, default_registry

    ctx = ToolContext(tmp_path)
    target = tmp_path / "module.py"
    target.write_text("original")
    reg = default_registry()
    await reg.execute(ctx, "read_file", {"path": "module.py"})
    result = await reg.execute(
        ctx, "edit_file", {"path": "module.py", "new_string": "replacement"}
    )
    assert result.is_error and target.read_text() == "original"
    await ctx.session.aclose()


@pytest.mark.parametrize(
    "url,enabled", [(URL, True), ("https://remote.example/v1", False)]
)
async def test_local_line_fields_remain_required_between_edits_and_after_a_rejection(
    tmp_path, url, enabled
):
    from mewcode.agent.loop import AgentLoop
    from mewcode.conversation import Conversation
    from mewcode.subagent.coordination import Collaboration
    from mewcode.tools import ToolContext, default_registry

    def edit(path):
        return (
            "edit_file",
            {"path": path, "start_line": 1, "end_line": 1, "new_string": "n = 2"},
        )

    # 复现小模型第一次遗漏两项定位参数、随后依次修改两份文件的情况。
    actions = [
        [("read_file", {"path": name}) for name in ("a.py", "b.py")],
        [("edit_file", {"path": "a.py", "new_string": "n = 99"})],
        [edit("a.py")],
        [edit("b.py")],
    ]
    bodies = []

    def serve(req):
        bodies.append(json.loads(req.read()))
        index = len(bodies) - 1
        if index < len(actions):
            if index == 2:
                assert (tmp_path / "a.py").read_text() == "n = 1\n"
            body = frame(actions[index])
        else:
            body = (
                b'data: {"choices":[{"delta":{"content":"done"},"finish_reason":"stop"}]}'
                b"\n\ndata: [DONE]\n\n"
            )
        return httpx.Response(200, content=body, headers={"server": "llama.cpp"})

    for name in ("a.py", "b.py"):
        (tmp_path / name).write_text("n = 1\n")
    cfg = Config("openai", "m", url, "k")
    ctx = ToolContext(tmp_path)
    registry = default_registry()
    conv = Conversation()
    task = "修复程序"
    conv.add("user", task)
    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        loop = AgentLoop(
            OpenAIProvider(cfg, client),
            registry,
            ctx,
            collaboration=Collaboration(cfg, task),
        )
        try:
            async for _ in loop.run(conv, system="lead", tools=registry.specs()):
                pass
        finally:
            await ctx.session.aclose()

    def required(body):
        return next(
            t["function"]["parameters"]["required"]
            for t in body["tools"]
            if t["function"]["name"] == "edit_file"
        )

    assert len(bodies) == 5
    for body in bodies[1:4]:
        assert ("start_line" in required(body)) == enabled
        assert ("end_line" in required(body)) == enabled
        assert "tool_choice" not in body
    assert "start_line" not in required(bodies[4])
    assert all((tmp_path / p).read_text() == "n = 2\n" for p in ("a.py", "b.py"))


async def test_local_bounds_follow_current_reads_and_never_expand_edit_rights(tmp_path):
    from mewcode.tools import ToolContext, default_registry
    from mewcode.tools.spans import ReadSpan
    from mewcode.turn import TurnState

    ctx = ToolContext(tmp_path, turn=TurnState())
    reg = default_registry()
    editor = reg.get("edit_file")

    def bounds(first, last):
        spec = editor.action_spec(ctx)
        for field in ("start_line", "end_line"):
            schema = spec.parameters["properties"][field]
            assert (schema["minimum"], schema["maximum"]) == (first, last)
        assert "新内容" in spec.description and "原文件" in spec.description
        assert str(tmp_path) not in str(spec.parameters)

    path = tmp_path / "notes.txt"
    data = b"a\nb\nc\nd\ne\n"
    path.write_bytes(data)
    ctx.read_spans[tmp_path / "prior"] = ReadSpan.record("old", b"w", 1, 900)
    await reg.execute(ctx, "read_file", {"path": path.name, "offset": 2, "limit": 2})
    bounds(2, 3)
    other = tmp_path / "second.txt"
    other.write_bytes(data)
    await reg.execute(ctx, "read_file", {"path": other.name, "offset": 5})
    bounds(2, 5)
    bad = await reg.execute(
        ctx,
        "edit_file",
        {"path": path.name, "start_line": 2, "end_line": 5, "new_string": "skip"},
    )
    assert bad.is_error and path.read_bytes() == data and not ctx.turn.changes
    await reg.execute(ctx, "read_file", {"path": other.name, "offset": 50})
    bounds(2, 3)
    await reg.execute(ctx, "read_file", {"path": path.name, "offset": 4})
    bounds(4, 5)
    assert "maximum" not in editor.spec().parameters["properties"]["start_line"]
    await ctx.session.aclose()


async def test_identical_edit_is_not_a_change_and_keeps_the_read_version(tmp_path):
    from mewcode.tools import ToolContext, default_registry
    from mewcode.turn import TurnState

    ctx = ToolContext(tmp_path, turn=TurnState())
    reg = default_registry()
    path = tmp_path / "job.py"
    path.write_bytes(b"value = 1\n")
    await reg.execute(ctx, "read_file", {"path": path.name})
    args = {
        "path": path.name,
        "start_line": 1,
        "end_line": 1,
        "new_string": "value = 1",
    }
    result = await reg.execute(ctx, "edit_file", args)
    assert result.is_error and "无变化" in result.content
    assert "不要重复" in result.content
    assert not ctx.turn.changes and path in ctx.read_spans
    changed = await reg.execute(ctx, "edit_file", {**args, "new_string": "value = 2"})
    assert not changed.is_error and len(ctx.turn.changes) == 1
    await ctx.session.aclose()
