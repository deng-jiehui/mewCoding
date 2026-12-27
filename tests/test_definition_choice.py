"""本机模型可选完整定义，实际执行和权限检查仍使用显式路径与行号。"""

import pytest

from mewcode.agent.events import ToolCallEnd, ToolCallStart
from mewcode.agent.loop import AgentLoop
from mewcode.config import CollaborationConfig, Config
from mewcode.conversation import Conversation
from mewcode.providers.base import Done, TextDelta, ToolCallDone
from mewcode.providers.openai import OpenAIProvider
from mewcode.subagent.coordination import Collaboration
from mewcode.tools import ToolContext, default_registry
from mewcode.tools.file_tools import EditFileTool, ReadFileTool
from mewcode.turn import TurnState

FIRST = "from lib import go\n\n\ndef run(n):\n    return go(n)\n"
OTHER = "@classmethod\nasync def go(n):\n    return n\n"


async def focus(root, data=FIRST, path="job.py", **options):
    (root / path).write_bytes(data.encode())
    ctx = ToolContext(root, turn=TurnState())
    result = await ReadFileTool().run(ctx, path=path, **options)
    assert not result.is_error
    return ctx, EditFileTool().action_spec(ctx)


def targets(spec):
    return spec.parameters["properties"]["target"]["enum"]


async def test_choose_previously_read_definitions_with_decorators(tmp_path):
    ctx, _ = await focus(tmp_path)
    (tmp_path / "lib.py").write_bytes(OTHER.encode())
    await ReadFileTool().run(ctx, path="lib.py")
    view = EditFileTool().action_spec(ctx)
    assert view.parameters["required"] == ["target", "new_string"]
    assert set(targets(view)) == {"job.py::run [4-5]", "lib.py::go [1-3]"}
    assert str(tmp_path) not in repr(view)
    assert "target" not in EditFileTool().spec().parameters["properties"]
    ctx.turn = TurnState()
    assert "target" not in EditFileTool().action_spec(ctx).parameters["properties"]


@pytest.mark.parametrize(
    ("data", "path", "options"),
    [
        (FIRST, "code.txt", {}),
        (FIRST, "code.py", {"offset": 4}),
        (FIRST + "\nx = 2\n", "code.py", {"limit": 5}),
        ("def broken(x):\npass", "code.py", {}),
        ("def f(): return 2\n" + "\n" * 100, "code.py", {}),
        ("def f(): return 2\n" + "#" * 9000, "code.py", {}),
        ("def f():\n    return 2\n", "not\ntrusted.py", {}),
        ("# a\x0bhidden\ndef f(): return 2\n", "code.py", {}),
        ("def f(): return 1\ndef f(): return 2\n", "code.py", {}),
        ("class C:\n    def run(self): return 1\n", "code.py", {}),
        ("a = 2; b = 3\ndef update(): return a\n", "code.py", {}),
        ("n = 3\n", "code.py", {}),
        ("def f(): return 2\n", "a b.py", {}),
    ],
)
async def test_unsupported_or_partial_file_keeps_the_line_interface(
    tmp_path, data, path, options
):
    if "\n" in path:
        # Windows 不允许在真实文件名里使用换行。
        ctx, _ = await focus(tmp_path)
        span = ctx.read_spans.pop((tmp_path / "job.py").resolve())
        ctx.read_spans[tmp_path / path] = span
        view = EditFileTool().action_spec(ctx)
    else:
        _, view = await focus(tmp_path, data, path, **options)
    assert "start_line" in view.parameters["required"]


async def test_module_constants_keep_exact_ranges_and_no_literal_leaks(tmp_path):
    data = 'OPTIONS = {\n    "secret": 0,\n}\n\ndef step(): return OPTIONS\n'
    _, view = await focus(tmp_path, data)
    assert targets(view) == ["job.py::OPTIONS [1-3]", "job.py::step [5-5]"]
    assert "secret" not in repr(view)


async def test_read_context_revoked_and_malformed_targets_do_not_write(tmp_path):
    ctx, spec = await focus(tmp_path)
    name = targets(spec)[0]
    changed = FIRST + "# 用户的后续修改\n"
    (tmp_path / "job.py").write_bytes(changed.encode())
    registry = default_registry()
    for fields in (
        {"target": name},
        {"target": "a.py::run [1-9]"},
        {"target": []},
        {"target": name, "path": "job.py", "start_line": 1, "end_line": 1},
    ):
        call = spec.expand(
            ToolCallDone(
                "id", "edit_file", dict(fields, new_string="def run(n): return n")
            )
        )
        result = await registry.execute(ctx, call.name, call.input)
        assert result.is_error
    assert (tmp_path / "job.py").read_bytes() == changed.encode()
    ctx.read_spans.clear()
    assert "target" not in EditFileTool().action_spec(ctx).parameters["properties"]


@pytest.mark.parametrize("denied", [False, True])
async def test_resolution_before_permissions_hooks_events_and_execution(
    tmp_path, denied
):
    (tmp_path / "job.py").write_bytes(FIRST.replace("\n", "\r\n").encode())
    seen = []

    class Hook:
        async def tool_pre(self, name, raw, arg):
            if name == "edit_file":
                seen.append(raw)
                if denied:
                    return "禁止本轮编辑"

        async def fire(self, *args, **kwargs):
            pass

    class Model(OpenAIProvider):
        async def stream(self, messages, *, system=None, tools=None):
            if not seen and not ctx.read_spans:
                yield ToolCallDone("open", "read_file", {"path": "job.py"})
                yield Done("tool_calls", None)
                return
            if seen:
                yield TextDelta("结束")
                yield Done("stop", None)
                return
            body = self._payload(messages, system, tools)
            edit = next(
                item["function"]
                for item in body["tools"]
                if item["function"]["name"] == "edit_file"
            )
            options = edit["parameters"]["properties"]["target"]["enum"]
            assert options == ["job.py::run [4-5]"]
            yield ToolCallDone(
                "change",
                "edit_file",
                {"target": options[0], "new_string": "def run(n): return n"},
            )
            yield Done("tool_calls", None)

    cfg = Config(
        "openai",
        "local",
        "http://127.0.0.1:8000/v1",
        "local",
        collaboration=CollaborationConfig(mode="lead"),
    )
    model = Model(cfg)
    ctx = ToolContext(tmp_path, hooks=Hook())
    task = "修改 job.py 中的函数"
    reg = default_registry()
    conv = Conversation()
    conv.add("user", task)
    loop = AgentLoop(
        model, reg, ctx, max_iterations=3, collaboration=Collaboration(cfg, task)
    )
    try:
        events = [e async for e in loop.run(conv, system="test", tools=reg.specs())]
        assert [(x["path"], x["start_line"], x["end_line"]) for x in seen] == [
            ("job.py", 4, 5)
        ]
        start = next(
            e for e in events if isinstance(e, ToolCallStart) and e.name == "edit_file"
        )
        assert "target" not in start.input and start.input["start_line"] == 4
        end = next(
            e for e in events if isinstance(e, ToolCallEnd) and e.name == "edit_file"
        )
        assert end.result.is_error is denied
        expected = FIRST if denied else FIRST.split("def")[0] + "def run(n): return n\n"
        assert (tmp_path / "job.py").read_bytes() == expected.replace(
            "\n", "\r\n"
        ).encode()
    finally:
        await model._client.aclose()
        await ctx.session.aclose()


@pytest.mark.parametrize("before", ["unseen", "changed", "partial", "same"])
async def test_a_combined_read_and_write_cannot_expand_visible_lines(tmp_path, before):
    """同一个模型响应中的读取结果，模型还没有实际看过。"""
    ctx = ToolContext(tmp_path, turn=TurnState())
    path = tmp_path / "job.py"
    path.write_bytes(FIRST.encode())
    reg = default_registry()
    if before != "unseen":
        args = {"path": path.name}
        if before == "partial":
            args["limit"] = 1
        read = await reg.execute(ctx, "read_file", args)
        assert not read.is_error
    if before == "changed":
        path.write_bytes(FIRST.replace("return go(n)", "return go(n + 1)").encode())
    original = path.read_bytes()
    loop = AgentLoop(None, reg, ctx)
    calls = [
        ToolCallDone("r", "read_file", {"path": path.name}),
        ToolCallDone(
            "e",
            "edit_file",
            {
                "path": path.name,
                "start_line": 5,
                "end_line": 5,
                "new_string": "    return n",
            },
        ),
    ]
    events = [event async for event in loop._execute(calls)]
    assert isinstance(events[-1], ToolCallEnd)
    if before == "same":
        assert not events[-1].result.is_error
        assert path.read_bytes() == FIRST.replace("go(n)", "n").encode()
        assert not ctx.read_spans
    else:
        assert events[-1].result.is_error
        assert path.read_bytes() == original
        assert ctx.read_spans[path.resolve()].last == 5
        # 回执在下一轮实际可见时，相同修改现在可以执行。
        retry = [event async for event in loop._execute(calls[1:])]
        assert not retry[-1].result.is_error
    await ctx.session.aclose()


@pytest.mark.parametrize(
    ("bad", "kind"),
    [
        ("def run(n):    a = n\n    return a", "缩进"),
        ("def run(n)\n    return private_marker", "语法"),
        ("def run(n):\n    return (n +", "语法"),
    ],
)
async def test_local_definition_edit_preserves_the_read_version_on_bad_syntax(
    tmp_path, bad, kind
):
    source = FIRST.replace("\n", "\r\n").encode()
    path = tmp_path / "job.py"
    path.write_bytes(source)
    ctx = ToolContext(tmp_path)
    reg = default_registry()

    class Model(OpenAIProvider):
        step = 0

        async def stream(self, messages, *, system=None, tools=None):
            self.step += 1
            if self.step == 1:
                yield ToolCallDone("open", "read_file", {"path": "job.py"})
            elif self.step <= 3:
                if self.step == 3:
                    assert path.read_bytes() == source
                edit = tools.focused
                assert targets(edit) == ["job.py::run [4-5]"]
                code = bad if self.step == 2 else "def run(n):\n    return n + 1"
                yield ToolCallDone(
                    str(self.step),
                    "edit_file",
                    {"target": targets(edit)[0], "new_string": code},
                )
            else:
                yield TextDelta("已处理")
                yield Done("stop", None)
                return
            yield Done("tool_calls", None)

    cfg = Config(
        "openai",
        "local",
        "http://127.0.0.1:8000/v1",
        "local",
        collaboration=CollaborationConfig(mode="lead"),
    )
    model = Model(cfg)
    task = "修改 job.py 中的函数"
    conv = Conversation()
    conv.add("user", task)
    loop = AgentLoop(
        model, reg, ctx, max_iterations=4, collaboration=Collaboration(cfg, task)
    )
    try:
        events = [e async for e in loop.run(conv, system="test", tools=reg.specs())]
    finally:
        await model._client.aclose()
    first, second = [
        e.result for e in events if isinstance(e, ToolCallEnd) and e.name == "edit_file"
    ]
    assert first.is_error and "未写入" in first.content and kind in first.content
    assert "private_marker" not in first.content
    assert not second.is_error
    assert path.read_bytes() == source.replace(b"return go(n)", b"return n + 1")


async def test_plain_line_edit_can_still_stage_incomplete_syntax(tmp_path):
    ctx, _ = await focus(tmp_path)
    result = await EditFileTool().run(
        ctx, path="job.py", start_line=4, end_line=5, new_string="def partial("
    )
    assert not result.is_error and "语法" in result.content
    assert (tmp_path / "job.py").read_bytes().endswith(b"def partial(\n")


@pytest.mark.parametrize(
    ("task", "one_line"),
    [
        ("修改 job.py 的参数，只改一行。", True),
        ("修复 job.py 的返回值，仅修改第 5 行", True),
        ("Update job.py. Change only one line and keep the rest.", True),
        ("Edit job.py, just change line 5.", True),
        ("修改 job.py，需要补充一行注释", False),
        ("改写 job.py，不要只改一行。", False),
        ("这个修改不只改一行，需要重构 job.py。", False),
        ("Don't just edit one line. Rework the whole script.", False),
        ("修改 job.py，实现每次只读一行的新接口", False),
        ("修改 job.py。对每个异常仅输出一行。", False),
        ("Update job.py so it can read one line at a time.", False),
    ],
)
async def test_local_edit_scope_respects_an_explicit_one_line_change(
    tmp_path, task, one_line
):
    from mewcode.agent.progress import TurnProgress

    ctx, default = await focus(tmp_path)
    assert "target" in default.parameters["properties"]
    cfg = Config(
        "openai",
        "local",
        "http://localhost:8000/v1",
        "local",
        collaboration=CollaborationConfig(mode="lead"),
    )
    provider = OpenAIProvider(cfg)
    registry = default_registry()
    loop = AgentLoop(
        provider,
        registry,
        ctx,
        max_iterations=4,
        collaboration=Collaboration(cfg, task),
    )
    try:
        actions = loop._action_tools(registry.specs(), TurnProgress(), True, 3)
        spec = actions.focused
        if one_line:
            assert spec.parameters["required"] == [
                "path",
                "start_line",
                "end_line",
                "new_string",
            ]
            assert "同一行" in spec.description
        else:
            assert spec.parameters == default.parameters
    finally:
        await provider._client.aclose()
        await ctx.session.aclose()


@pytest.mark.parametrize("mixed", [False, True])
async def test_failed_label_switches_to_explicit_range_for_this_turn(tmp_path, mixed):
    path = tmp_path / "job.py"
    path.write_bytes(FIRST.encode())
    ctx = ToolContext(tmp_path)
    reg = default_registry()
    line_args = {
        "path": "job.py",
        "start_line": 4,
        "end_line": 5,
        "new_string": "def run(n): return n",
    }

    class Model(OpenAIProvider):
        step = 0

        async def stream(self, messages, *, system=None, tools=None):
            self.step += 1
            if self.step == 1:
                yield ToolCallDone("read", "read_file", {"path": "job.py"})
            elif self.step == 2:
                label = targets(tools.focused)[0]
                args = {"target": label, **(line_args if mixed else {})}
                yield ToolCallDone("bad", "edit_file", args)
            elif self.step == 3:
                assert path.read_bytes() == FIRST.encode()
                assert set(tools.focused.parameters["required"]) == set(line_args)
                assert "用户限定一行" not in tools.focused.description
                yield ToolCallDone("good", "edit_file", line_args)
            else:
                yield TextDelta("已处理")
                yield Done("stop", None)
                return
            yield Done("tool_calls", None)

    cfg = Config(
        "openai",
        "local",
        "http://localhost:8000/v1",
        "local",
        collaboration=CollaborationConfig(mode="lead"),
    )
    prompt = "修改 job.py 中的函数"
    model = Model(cfg)
    conv = Conversation()
    conv.add("user", prompt)
    loop = AgentLoop(
        model, reg, ctx, max_iterations=4, collaboration=Collaboration(cfg, prompt)
    )
    try:
        results = [
            e.result
            async for e in loop.run(conv, system="test", tools=reg.specs())
            if isinstance(e, ToolCallEnd) and e.name == "edit_file"
        ]
        assert [item.is_error for item in results] == [True, False]
        assert "target" in results[0].content
        assert (
            path.read_bytes()
            == (FIRST.split("def")[0] + "def run(n): return n\n").encode()
        )
    finally:
        await model._client.aclose()
        await ctx.session.aclose()


async def test_stale_target_mixed_with_valid_range_does_not_write(tmp_path):
    ctx, spec = await focus(tmp_path)
    try:
        changed = await default_registry().execute(
            ctx,
            "edit_file",
            {
                "target": targets(spec)[0],
                "path": "job.py",
                "start_line": 1,
                "end_line": 1,
                "new_string": "",
            },
        )
        assert changed.is_error and "target" in changed.content
        assert (tmp_path / "job.py").read_bytes() == FIRST.encode()
    finally:
        await ctx.session.aclose()
