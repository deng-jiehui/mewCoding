"""明确的修改任务复用主任务真实读取，临时证据不进入会话。"""

import pytest

from mewcode.agent.events import AgentDone, CoordinationOut
from mewcode.agent.loop import AgentLoop
from mewcode.config import CollaborationConfig, Config
from mewcode.conversation import Conversation
from mewcode.permission.engine import PermissionEngine
from mewcode.providers.base import Done, TextDelta, ToolCallDone
from mewcode.providers.openai import OpenAIProvider
from mewcode.subagent.coordination import Collaboration, route
from mewcode.tools import ToolContext, default_registry

TASK = "请修改 a.py 和 b.py 中的常量"


class Capture(OpenAIProvider):
    def __init__(self, cfg, edit=False):
        super().__init__(cfg)
        self.edit = edit
        self.lead = []
        self.agents = []

    async def stream(self, messages, *, system=None, tools=None):
        body = self._payload(messages, system, tools)
        if system != "lead":
            self.agents.append(body)
            yield TextDelta('{"findings":[]}')
        else:
            self.lead.append(body)
            if len(self.lead) == 1 and self.edit:
                yield ToolCallDone(
                    "write-1",
                    "edit_file",
                    {
                        "path": "a.py",
                        "start_line": 1,
                        "end_line": 1,
                        "new_string": "x = 3",
                    },
                )
            else:
                yield TextDelta("结束")
        yield Done("stop", None)


async def exercise(
    root,
    text=TASK,
    *,
    mode="lead",
    edit=False,
    url="http://localhost:2626/v1",
    context=None,
    enabled=True,
    reg=None,
    compactor=None,
    learning=None,
    commands=(),
):
    cfg = Config(
        "openai",
        "fixture",
        url,
        "dummy",
        collaboration=CollaborationConfig(
            mode=mode, max_rounds=1, local_action_choice=enabled
        ),
    )
    provider = Capture(cfg, edit)
    ctx = context or ToolContext(root)
    reg = reg or default_registry()
    conv = Conversation()
    conv.add("user", text)
    loop = AgentLoop(
        provider,
        reg,
        ctx,
        max_iterations=4,
        compactor=compactor,
        learning=learning,
        verification_commands=commands,
        collaboration=Collaboration(cfg, text),
    )
    try:
        events = [
            e
            async for e in loop.run(
                conv, system="lead", tools=reg.specs_filtered(allowed=ctx.allowed_tools)
            )
        ]
        assert isinstance(events[-1], AgentDone)
        return provider, ctx, conv, events
    finally:
        await provider._client.aclose()
        await ctx.session.aclose()


@pytest.fixture
def project(tmp_path):
    (tmp_path / "a.py").write_bytes(b"x = 1\n")
    (tmp_path / "b.py").write_bytes(b"y = 2\n")
    return tmp_path


def tool_results(body):
    return [m["content"] for m in body["messages"] if m["role"] == "tool"]


@pytest.mark.parametrize("mode", ["lead", "auto"])
async def test_real_read_per_file_without_duplicated_evidence(
    project, mode, monkeypatch
):
    calls = []
    registry = default_registry()
    reader = registry.get("read_file")
    run = reader.run

    async def observe(ctx, path, **kwargs):
        calls.append((ctx, path))
        return await run(ctx, path, **kwargs)

    monkeypatch.setattr(reader, "run", observe)
    probe, ctx, conv, events = await exercise(project, mode=mode, reg=registry)
    assert calls == [(ctx, "a.py"), (ctx, "b.py")]
    body = probe.lead[0]
    assert [m["role"] for m in body["messages"]] == [
        "system",
        "user",
        "assistant",
        "tool",
        "tool",
        "user",
    ]
    assert "主任务已用 read_file" in body["messages"][-1]["content"]
    assert len(tool_results(body)) == 2
    assert str(body).count("1│x = 1") == 1 and str(body).count("1│y = 2") == 1
    assert str(project) not in str(tool_results(body))
    assert "1│" not in str(conv.messages) + ctx.turn.model_dump_json()
    assert any(isinstance(e, CoordinationOut) and "预读" in e.message for e in events)
    assert "tool_choice" not in body
    editor = next(
        t["function"] for t in body["tools"] if t["function"]["name"] == "edit_file"
    )
    assert "start_line" in editor["parameters"]["required"]
    if mode == "auto":
        assert len(probe.agents) == 2
        for child in probe.agents:
            assert ("x = 1" in str(child)) != ("y = 2" in str(child))
        assert all(not w.tool_count for w in ctx.turn.coordination.workers)
    else:
        assert not probe.agents


async def test_primary_can_edit_only_the_verified_version(project):
    probe, ctx, _, _ = await exercise(project, edit=True)
    assert (project / "a.py").read_bytes() == b"x = 3\n"
    assert (project / "a.py").resolve() not in ctx.read_spans
    assert len(tool_results(probe.lead[1])) == 3


@pytest.mark.parametrize(
    "options",
    [
        {"enabled": False},
        {"mode": "off"},
        {"url": "https://example.org/v1"},
        {"text": "审查 a.py 和 b.py"},
        {"text": "请修改 a.py"},
        {"text": "请使用多智能体修改 a.py 和 b.py"},
        {"text": "请先等我确认再修改 a.py 和 b.py"},
        {"text": "请修改 a.py b.py c.py d.py e.py f.py g.py"},
    ],
)
async def test_unrelated_or_disabled_requests_keep_normal_tools(project, options):
    probe, ctx, _, _ = await exercise(project, **options)
    assert not tool_results(probe.lead[0])
    assert not ctx.read_spans


@pytest.mark.parametrize("restriction", ["strict", "read_only", "no_read", "no_edit"])
async def test_respects_primary_permissions(project, restriction):
    ctx = ToolContext(project)
    if restriction == "strict":
        ctx.permission = PermissionEngine(project, mode="strict")
    elif restriction == "read_only":
        ctx.allow_read_only = True
    elif restriction == "no_read":
        ctx.allowed_tools = frozenset({"edit_file"})
    else:
        ctx.allowed_tools = frozenset({"read_file"})
    probe, ctx, _, _ = await exercise(project, context=ctx)
    assert not tool_results(probe.lead[0])
    assert not ctx.read_spans
    assert "x = 1" not in str(probe.lead)


@pytest.mark.parametrize(
    "data", [b"api_key='secret-for-test'\n", b"line\n" * 61, b"z" * 1300]
)
async def test_filtered_or_partial_read_does_not_grant_a_line_edit(project, data):
    (project / "a.py").write_bytes(data)
    probe, ctx, _, _ = await exercise(project, mode="auto")
    assert all("secret-for-test" not in str(b) for b in [probe.lead, probe.agents])
    assert len(tool_results(probe.lead[0])) == 1
    assert set(ctx.read_spans) == {(project / "b.py").resolve()}


async def test_compaction_drops_preloaded_text_and_preloaded_edit_scope(project):
    from mewcode.providers.base import Message

    class Compact:
        async def before_request(self, conv, provider):
            return [Message("user", "任务已压缩")], []

    probe, ctx, _, _ = await exercise(
        project, TASK + "，读入 [name, age, score]", compactor=Compact(), edit=True
    )
    assert "字段下标" not in str(probe.lead)
    assert "1│x = 1" not in str(probe.lead)
    assert "主任务已用 read_file" not in str(probe.lead)
    assert not ctx.read_spans
    assert (project / "a.py").read_bytes() == b"x = 1\n"


def test_independent_reads_are_not_a_prohibition():
    assert route("请分别读取 a.py 和 b.py 并修改").mode == "parallel"


@pytest.mark.parametrize(
    ("mode", "text"),
    [
        ("auto", "修复 a.py 的默认值。仅改一行并验证。"),
        ("lead", "Update a.py. Only change one line."),
    ],
)
async def test_single_named_line_uses_real_primary_read_and_no_agent(
    project, mode, text
):
    probe, ctx, _, _ = await exercise(project, text, mode=mode, edit=True)
    assert len(tool_results(probe.lead[0])) == 1
    assert "x = 1" in tool_results(probe.lead[0])[0]
    assert not probe.agents
    assert (project / "a.py").read_bytes() == b"x = 3\n"
    assert not ctx.read_spans


@pytest.mark.parametrize(
    "text",
    [
        "修改 a.py，仅改一行，不要读取文件。",
        "Update a.py. Only change one line. Do not read files.",
        "修改 a.py 和 b.py，禁止预读文件。",
        "修改 a.py，仅改一行，不可先读代码。",
        "先等我确认再修改 a.py，只改一行。",
        "修改 a.py，不要只改一行。",
        "修复 ../a.py，只改一行。",
        "修复 https://example.org/a.py，只改一行。",
        "修改 a.py 和 b.py，仅改一行。",
        "修改代码，仅改一行，具体位置待定。",
    ],
)
async def test_ambiguous_or_prohibited_read_is_never_implicit(project, text):
    probe, ctx, _, _ = await exercise(project, text)
    assert not tool_results(probe.lead[0])
    assert not ctx.read_spans


async def test_verified_preloads_can_support_a_skill_without_saving_source(project):
    from mewcode.evolution.adaptation import LearningTurn, LocalLearning
    from mewcode.tools import Tool, ToolResult

    class Verify(Tool):
        name = "run_command"

        async def run(self, ctx, **kwargs):
            assert (ctx.cwd / "a.py").read_bytes().strip() == b"x = 3"
            return ToolResult("ok", exit_code=0, executed=True)

    home = project / "identity"
    registry = default_registry()
    registry.register(Verify())
    for i in range(3):
        (project / "a.py").write_text(
            f"x = {10 + i}  # opaque-sample", encoding="utf-8"
        )
        task = f"修复 a.py 和 b.py 的计算问题 {i}"
        store = LocalLearning(home, project)
        turn = LearningTurn(store, task)
        assert not store.hint(task, {"workflow-fix": "1"})
        _, _, _, events = await exercise(
            project, task, reg=registry, edit=True, learning=turn, commands=("check",)
        )
        assert events[-1].reason == "completed"
        assert turn.steps == ["read_file", "edit_file"]
    active = LocalLearning(home, project)
    hint = active.hint("再修复", {"workflow-fix": "1"})
    assert "技能经验" in hint and "read_file → edit_file" in hint
    assert "opaque-sample" not in active.control("show") and "a.py" not in hint
    assert not active.hint("再修复", {"workflow-fix": "2"})
    assert not LocalLearning(home, project / "other").hint(
        "修复", {"workflow-fix": "1"}
    )


@pytest.mark.parametrize(
    "reason", ["preload_disabled", "tool_disabled", "large", "blocked"]
)
async def test_unavailable_preloads_never_become_skill_steps(project, reason):
    from mewcode.evolution.adaptation import LearningTurn, LocalLearning

    task = "修复 a.py 和 b.py 的错误"
    if reason == "blocked":
        task += "，禁止预读文件。"
    if reason == "large":
        for path in project.glob("*.py"):
            path.write_text("x = 1\n" * 100, encoding="utf-8")
    ctx = ToolContext(project)
    if reason == "tool_disabled":
        ctx.allowed_tools = frozenset({"edit_file"})
    turn = LearningTurn(LocalLearning(project / "identity", project), task)
    await exercise(
        project, task, context=ctx, learning=turn, enabled=reason != "preload_disabled"
    )
    assert turn.steps == []


@pytest.mark.parametrize("command_passed", [True, False])
async def test_learned_report_shape_is_delayed_until_after_edit_and_check(
    project, monkeypatch, command_passed
):
    from mewcode.evolution.adaptation import LearningTurn, LocalLearning
    from mewcode.tools import Tool, ToolResult

    class Verify(Tool):
        name = "run_command"

        async def run(self, ctx, **kwargs):
            return ToolResult(
                "checked",
                is_error=not command_passed,
                exit_code=int(not command_passed),
                executed=True,
            )

    original = Capture.stream

    async def stream(self, messages, *, system=None, tools=None):
        if system == "lead" and len(self.lead) == 1:
            self.lead.append(self._payload(messages, system, tools))
            yield ToolCallDone("test", "run_command", {"command": "check"})
            yield Done("tool_calls", None)
        else:
            async for event in original(self, messages, system=system, tools=tools):
                yield event

    monkeypatch.setattr(Capture, "stream", stream)
    registry = default_registry()
    registry.register(Verify())
    store = LocalLearning(project / "identity", project)
    for i in range(3):
        store.complete(
            str(i),
            f"修复函数 {i}",
            {"workflow-fix": "1"},
            ["read_file", "edit_file"],
            True,
        )
    prompt = "修复 a.py 中常量，仅修改一行。这次请用表格汇报结果。"
    model, _, conv, _ = await exercise(
        project,
        prompt,
        reg=registry,
        edit=True,
        learning=LearningTurn(store, prompt),
        commands=("check",),
    )
    assert (project / "a.py").read_bytes().strip() == b"x = 3"
    assert len(model.lead) >= 3
    for i, body in enumerate(model.lead[:3]):
        text = str(body["messages"])
        assert "技能经验" in text
        assert ("本轮明确要求" in text) == (i == 2 and command_passed)
    assert "本轮明确要求" not in str(conv.messages)


@pytest.mark.parametrize(
    ("schema", "expected"),
    [
        ('["move", ref, user_id, qty]', '0="move" 1=ref 2=user_id 3=qty'),
        ("[时刻，名字，分值]", "0=时刻 1=名字 2=分值"),
        ("['drop', key]", "0='drop' 1=key"),
    ],
)
async def test_local_edit_shows_record_offsets_only_on_original_prompt(
    project, schema, expected
):
    prompt = f"请修改 a.py 和 b.py，兼容新记录 {schema} 以及旧记录。"
    probe, _, conv, _ = await exercise(project, prompt)
    messages = probe.lead[0]["messages"]
    assert prompt in messages[1]["content"]
    assert expected in messages[1]["content"]
    assert "字段下标" not in str(messages[2:]) + str(messages[0]) + str(conv.messages)
    assert conv.messages[0].content == prompt


@pytest.mark.parametrize(
    "text",
    [
        "dict[str, int, int]",
        "[a, b]",
        '[["move",name,age]]',
        '["move","token","secret"]',
        "[a, b, input()]",
        "[1,2,3]",
        "[a, b, c](https://example.com/)",
        "[a,b,c,d,e,f,g,h,i]",
        "[name, age, x\\nprint]",
        '[1,2,"x"]',
        "[ [first, second, third], other ]",
        "[field, flag, name] (https://example.org/)",
        pytest.param("[a, b, c]" + "D" * 8000, id="too-long"),
    ],
)
def test_no_record_offsets_for_ambiguous_expressions(text):
    from mewcode.agent.progress import _record_indices
    from mewcode.providers.base import Message

    assert not _record_indices(Message("user", f"请修改 a.py 和 b.py，处理 {text}。"))


async def test_local_record_indices_ignore_file_contents_and_nonlocal_models(project):
    (project / "b.py").write_text("hidden = [first, second, third]\n", encoding="utf-8")
    provider, _, _, _ = await exercise(project)
    assert "字段下标" not in str(provider.lead)
    task = TASK + '，新增 ["entry", a, b] 事件'
    provider, _, _, _ = await exercise(project, task, url="https://example.org/v1")
    assert "字段下标" not in str(provider.lead)


@pytest.mark.parametrize(
    "requirement",
    [
        "新增分组统计，保持原有接口和入参兼容。",
        "支持可选统计级别，保留缺省行为。",
        "Extend the exporter. Preserve the existing API.",
        "Require backward compatibility with old clients.",
    ],
)
async def test_compatibility_constraints_precede_first_edit_without_changing_history(
    project, requirement
):
    prompt = TASK + "。" + requirement
    provider, _, conv, _ = await exercise(project, prompt)
    first = provider.lead[0]["messages"]
    assert prompt in first[1]["content"]
    assert "兼容检查" in first[1]["content"]
    assert "传入" in first[1]["content"] and "输出字段" in first[1]["content"]
    assert "兼容检查" not in str(conv.messages) + str(first[2:])


@pytest.mark.parametrize(
    "text",
    [
        "不要求向后兼容，直接升级。",
        "保持原有接口，但无需兼容旧版。",
        "Do not preserve the existing API.",
        "改名并同步所有调用方。",
        "分析潜在不兼容问题。",
    ],
)
def test_compatibility_prompt_only_follows_explicit_user_constraints(text):
    from mewcode.agent.progress import _compatibility_note
    from mewcode.providers.base import Message

    assert not _compatibility_note(Message("user", text))
    assert not _compatibility_note(Message("assistant", "请保持向后兼容。"))
