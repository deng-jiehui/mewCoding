"""自动协同的真实循环、任务边界和回流。"""

import asyncio
import json

import pytest

from mewcode.agent.events import AgentDone
from mewcode.agent.loop import AgentLoop
from mewcode.config import Config, parse_config
from mewcode.conversation import Conversation
from mewcode.errors import ConfigError, ProviderError
from mewcode.permission.engine import PermissionEngine
from mewcode.providers.base import Done, TextDelta, ToolCallDone
from mewcode.tools import ToolContext, default_registry

TASK = "重构前端的登录页面和后端 API，再补数据库迁移回归测试"


def config(**changes):
    return Config("openai", "fixture", "https://example.org", "dummy", **changes)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("把 README.md 的拼写改一下", "solo"),
        ("简单解释前端和后端的区别", "solo"),
        ("不要开启多智能体，重构前端、后端和数据库", "solo"),
        ("Fix a typo in src/foo.py then update its test", "solo"),
        ("先改接口，等我确认后再处理前端和数据库", "solo"),
        ("Review auth.py and billing.py for regressions", "parallel"),
        ("请几个子智能体并行排查偶发死锁", "parallel"),
        (TASK, "parallel"),
        ("排查项目中间歇出现的任务丢失，定位根因并设计回归用例和兼容方案", "assess"),
    ],
)
def test_route(text, expected):
    from mewcode.subagent.coordination import route

    assert route(text).mode == expected


def test_config_rejects_unbounded_delegation():
    with pytest.raises(ConfigError):
        parse_config(
            {
                "protocol": "openai",
                "api_key": "x",
                "model": "m",
                "base_url": "http://localhost",
                "collaboration": {"workers": 99},
            }
        )


class Probe:
    """模拟流式模型，工具调用、文件访问、会话及子循环均走真实实现。"""

    def __init__(self, failure=False, hang=False, write=False):
        self.failure = failure
        self.hang = hang
        self.write = write
        self.prompts = []
        self.busy = self.peak = 0
        self.entered = asyncio.Event()
        self.worker_tools = []

    async def stream(self, messages, *, system=None, tools=None):
        names = {t.name for t in tools}
        if system == "lead" or "write_file" in names:
            self.prompts.append(str(messages[-1].content))
            if self.write and len(self.prompts) == 1:
                yield ToolCallDone(
                    "change", "write_file", {"path": "task.py", "content": "fixed"}
                )
            else:
                yield TextDelta("汇总")
        elif not tools:
            yield TextDelta('{"tasks":["队列实现","重试逻辑"]}')
        else:
            self.worker_tools.append(names)
            if len(messages) == 1:
                self.busy += 1
                self.peak = max(self.peak, self.busy)
                self.entered.set()
                try:
                    if self.hang:
                        await asyncio.Future()
                    if self.failure and self.busy == 2:
                        raise ProviderError("秘密错误详情")
                    await asyncio.sleep(0.01)
                    yield ToolCallDone("read", "read_file", {"path": "task.py"})
                    yield ToolCallDone(
                        "bad", "write_file", {"path": "wrong", "content": "!"}
                    )
                finally:
                    self.busy -= 1
            else:
                yield TextDelta(
                    "已检查 task.py:1" if "│" in str(messages[-1].content) else "无证据"
                )
        yield Done("stop", {"input_tokens": 7, "output_tokens": 3})


async def drive(tmp_path, probe, text=TASK, ctx=None, **options):
    from mewcode.subagent.coordination import Collaboration

    cfg = parse_config(
        {
            "protocol": "openai",
            "api_key": "x",
            "model": "m",
            "base_url": "http://localhost",
            "collaboration": options,
        }
    )
    ctx = ctx or ToolContext(tmp_path)
    reg = default_registry()
    conv = Conversation()
    conv.add("user", text)
    agent = AgentLoop(probe, reg, ctx, collaboration=Collaboration(cfg, text))
    try:
        events = [
            e
            async for e in agent.run(
                conv, system="lead", tools=reg.specs_filtered(allowed=ctx.allowed_tools)
            )
        ]
        return ctx.turn, events, conv
    finally:
        await ctx.session.aclose()


async def test_workers_share_evidence_not_history_or_authority(tmp_path):
    (tmp_path / "task.py").write_text("x = 1")
    probe = Probe(write=True)
    state, events, conv = await drive(tmp_path, probe, workers=2)
    assert probe.peak == 2
    assert all(
        names <= {"read_file", "find_files", "search_code"}
        for names in probe.worker_tools
    )
    assert not (tmp_path / "wrong").exists()
    assert (tmp_path / "task.py").read_text() == "fixed"
    assert "已检查 task.py:1" in probe.prompts[0]
    assert "review" in probe.prompts[-1]
    assert [w.role for w in state.coordination.workers][-1] == "review"
    assert len(state.coordination.workers) == 3
    assert state.coordination.workers[0].evidence == ["task.py"]
    assert "已检查" not in str(conv.messages)
    assert events[-1] == AgentDone("completed")


async def test_partial_failure_does_not_discard_other_evidence(tmp_path):
    (tmp_path / "task.py").write_text("pass")
    probe = Probe(failure=True)
    state, events, _ = await drive(tmp_path, probe, workers=2)
    assert sorted(w.status for w in state.coordination.workers) == [
        "completed",
        "failed",
    ]
    assert "秘密错误详情" not in str(probe.prompts)
    assert "已检查" in probe.prompts[0] and "failed" in probe.prompts[0]
    assert events[-1].reason == "completed"


async def test_cancellation_joins_children_and_stops_lead(tmp_path):
    probe = Probe(hang=True)
    task = asyncio.create_task(drive(tmp_path, probe))
    await asyncio.wait_for(probe.entered.wait(), 2)
    task.cancel()
    _, events, _ = await asyncio.wait_for(task, 2)
    assert events[-1].reason == "cancelled"
    assert not probe.busy and not probe.prompts


async def test_deadline_does_not_leave_workers_running(tmp_path):
    probe = Probe(hang=True)
    state, events, _ = await drive(tmp_path, probe, timeout_seconds=0.1)
    assert not probe.busy and probe.prompts
    assert {w.status for w in state.coordination.workers} == {"timeout"}
    assert events[-1].reason == "completed"


async def test_parent_denial_and_allowlist_still_apply(tmp_path):
    (tmp_path / "task.py").write_text("private")
    ctx = ToolContext(
        tmp_path,
        allowed_tools=frozenset({"read_file"}),
        permission=PermissionEngine(tmp_path, mode="strict"),
    )
    probe = Probe()
    state, _, _ = await drive(tmp_path, probe, ctx=ctx)
    assert all(t == {"read_file"} for t in probe.worker_tools)
    assert all(not w.evidence for w in state.coordination.workers)
    assert "已检查" not in probe.prompts[0]
    assert not (tmp_path / "wrong").exists()


async def test_simple_task_and_off_spend_no_extra_requests(tmp_path):
    for text, opts in [("修正错别字", {}), (TASK, {"mode": "off"})]:
        probe = Probe()
        state, _, _ = await drive(tmp_path, probe, text=text, **opts)
        assert state.coordination.mode == "solo"
        assert probe.prompts == [text] and probe.worker_tools == []


async def test_ambiguous_request_can_be_split_semantically(tmp_path):
    probe = Probe()
    state, _, _ = await drive(
        tmp_path,
        probe,
        text="排查项目中间歇出现的任务丢失，定位根因并设计回归用例和兼容方案",
    )
    assert probe.peak == 2 and state.coordination.mode == "parallel"


async def test_no_team_rejects_hidden_delegation_and_nested_calls(tmp_path):
    ctx = ToolContext(tmp_path)
    state, _, _ = await drive(
        tmp_path, Probe(), text="不要使用子智能体，" + TASK, ctx=ctx
    )
    assert state.coordination.block_delegation
    reg = default_registry()
    for name in ("agent", "send_message"):
        result = await reg.execute(ctx, name, {})
        assert result.is_error and "限制" in result.content


async def test_headless_dispatches_and_reports_coordination(
    tmp_path, monkeypatch, capsys
):
    from mewcode.headless import run_once

    monkeypatch.chdir(tmp_path)
    (tmp_path / "task.py").write_text("pass")
    probe = Probe()
    code = await run_once(
        config(memory_enabled=False),
        probe,
        default_registry(),
        PermissionEngine(tmp_path),
        TASK,
        plan=False,
        allowed=["read_file"],
        trusted=True,
    )
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert code == 0 and events[-1]["reason"] == "completed"
    assert probe.peak >= 2 and "已检查" in probe.prompts[0]
    assert events[0]["kind"] == "CoordinationOut"


async def test_invalid_planner_output_defaults_to_solo(tmp_path):
    class Invalid(Probe):
        async def stream(self, messages, *, system=None, tools=None):
            if not tools:
                yield TextDelta('{"tasks":["only"]}')
                yield Done("stop", None)
                return
            async for event in super().stream(messages, system=system, tools=tools):
                yield event

    state, _, _ = await drive(tmp_path, Invalid(), text="调查整个项目的缓存过期问题")
    assert state.coordination.mode == "solo"


async def test_search_excludes_runtime_records_but_explicit_path_works(tmp_path):
    folder = tmp_path / ".mewcode"
    folder.mkdir()
    (folder / "record.txt").write_text("private_phrase")
    registry = default_registry()
    ctx = ToolContext(tmp_path)
    result = await registry.execute(ctx, "find_files", {"pattern": "*.txt"})
    assert "record.txt" not in result.content
    direct = await registry.execute(
        ctx, "find_files", {"pattern": "*.txt", "path": ".mewcode"}
    )
    assert "record.txt" in direct.content


@pytest.mark.parametrize("value", [False, {"mode": False}, {"mode": "off"}])
def test_yaml_off_disables_automatic_collaboration(value):
    cfg = parse_config(
        {
            "protocol": "openai",
            "model": "m",
            "base_url": "http://localhost",
            "api_key": "x",
            "collaboration": value,
        }
    )
    assert cfg.collaboration.mode == "off"


@pytest.mark.parametrize(
    "ending", ["不允许启动任何其他 agent", "这次不要并行", "Do not delegate."]
)
async def test_long_tasks_honor_final_restrictions(tmp_path, ending):
    state, _, _ = await drive(tmp_path, Probe(), text=TASK + "说明" * 5600 + ending)
    assert state.coordination.block_delegation
    assert not state.coordination.workers


@pytest.mark.parametrize(
    "text",
    [
        "先跑数据库迁移，成功后才能继续后端接口改造",
        "只解释如何设计前端和后端，不执行操作",
        "Explain how to implement frontend and backend APIs without changing code",
    ],
)
def test_dependent_or_explanation_tasks_are_not_parallelized(text):
    from mewcode.subagent.coordination import route

    assert route(text).mode == "solo"


class PlannerProbe(Probe):
    async def stream(self, messages, *, system=None, tools=None):
        if system == "lead" and len(messages) == 1:
            yield ToolCallDone(
                "plan",
                "update_plan",
                {
                    "steps": [
                        {"text": "分析前端表单 api.ts", "status": "in_progress"},
                        {"text": "排查后端路由 router.py", "status": "pending"},
                        {"text": "发布旧版本 deploy.py", "status": "completed"},
                    ]
                },
            )
            yield Done("stop", {})
        else:
            async for event in super().stream(messages, system=system, tools=tools):
                yield event


@pytest.mark.parametrize(
    "task,mode,count",
    [
        ("排查登录异常", "auto", 2),
        ("不要并行排查登录异常", "auto", 0),
        ("排查登录异常", "off", 0),
        ("帮我改错别字", "auto", 0),
    ],
)
async def test_new_plan_reassesses_before_edits_without_extra_planner_calls(
    tmp_path, task, mode, count
):
    (tmp_path / "task.py").write_text("test")
    probe = PlannerProbe()
    state, _, _ = await drive(tmp_path, probe, text=task, mode=mode)
    assert len(state.coordination.workers) == count
    if count:
        assert "task.py" in probe.prompts[-1]
        assert '"focus": "deploy.py"' not in probe.prompts[-1]
        assert state.coordination.planner_tokens == 0


class Guesser(Probe):
    async def stream(self, messages, *, system=None, tools=None):
        if system == "lead":
            self.prompts.append(str(messages[-1].content))
            yield TextDelta("汇总")
        else:
            self.worker_tools.append(str(messages[0].content))
            yield TextDelta("编造的调查结论")
        yield Done("stop", None)


async def test_no_evidence_means_no_unverified_investigation_injection(tmp_path):
    state, _, conv = await drive(tmp_path, probe := Guesser())
    assert all(w.status == "no_evidence" for w in state.coordination.workers)
    assert (
        "编造的调查结论" not in probe.prompts[0] and "no_evidence" in probe.prompts[0]
    )
    assert "编造的调查结论" not in str(conv.messages)


async def test_explicit_files_are_seeded_independently_and_raw_evidence_reaches_lead(
    tmp_path,
):
    (tmp_path / "client.py").write_text(
        "REQUEST_METHOD = 'GET'\napi_key='hidden-test-value'"
    )
    (tmp_path / "api.py").write_text("ACCEPTED_METHOD = 'POST'")
    probe = Guesser()
    state, _, conv = await drive(
        tmp_path, probe, text="审查 client.py 和 api.py 是否一致"
    )
    reports = state.coordination.workers
    assert [r.evidence for r in reports] == [["client.py"], ["api.py"]]
    assert all(r.tool_count == 1 for r in reports)
    assert all(
        ("REQUEST_METHOD" in worker) != ("ACCEPTED_METHOD" in worker)
        for worker in probe.worker_tools
    )
    assert (
        "REQUEST_METHOD" in probe.prompts[0] and "ACCEPTED_METHOD" in probe.prompts[0]
    )
    assert "hidden-test-value" not in str(probe.worker_tools) + str(probe.prompts)
    assert "REQUEST_METHOD" not in str(conv.messages) + state.model_dump_json()


async def test_preload_is_subject_to_the_same_read_permission(tmp_path):
    for name in ("client.py", "api.py"):
        (tmp_path / name).write_text("private_code")
    probe = Guesser()
    ctx = ToolContext(tmp_path, permission=PermissionEngine(tmp_path, mode="strict"))
    state, _, _ = await drive(tmp_path, probe, text="审查 client.py 和 api.py", ctx=ctx)
    assert all(w.status == "no_evidence" for w in state.coordination.workers)
    assert "private_code" not in str(probe.worker_tools) + str(probe.prompts)


async def test_single_file_worker_cannot_assert_cross_file_conclusions_without_matching_quote(
    tmp_path,
):
    (tmp_path / "client.py").write_text("CLIENT_MODE = 'A'")
    (tmp_path / "api.py").write_text("API_MODE = 'B'")

    class Claims(Probe):
        async def stream(self, messages, *, system=None, tools=None):
            if system == "lead":
                self.prompts.append(str(messages[-1].content))
                yield TextDelta("核实")
            else:
                path = "client.py" if "CLIENT_MODE" in str(messages[-1]) else "api.py"
                yield TextDelta(
                    json.dumps(
                        {
                            "findings": [
                                {
                                    "path": path,
                                    "line": 1,
                                    "quote": "API_MODE = 'B'",
                                    "observation": "实际提供模式 B",
                                },
                                {
                                    "path": path,
                                    "line": 3,
                                    "quote": "API_MODE = 'A'",
                                    "observation": "猜测两个模块一致",
                                },
                            ]
                        },
                        ensure_ascii=False,
                    )
                )
            yield Done("stop", None)

    probe = Claims()
    state, _, _ = await drive(tmp_path, probe, text="审查 client.py 和 api.py 是否一致")
    assert "猜测两个模块一致" not in probe.prompts[0]
    assert probe.prompts[0].count("实际提供模式 B") == 1
    assert [w.verified_findings for w in state.coordination.workers] == [0, 1]


async def test_explicit_collaboration_still_preserves_file_targets(tmp_path):
    for name in ("model.py", "view.py"):
        (tmp_path / name).write_text("safe = True")
    state, _, _ = await drive(
        tmp_path, Guesser(), text="请使用多智能体审查 model.py 和 view.py"
    )
    assert [w.evidence for w in state.coordination.workers] == [
        ["model.py"],
        ["view.py"],
    ]


async def test_null_search_root_is_valid_for_auto_worker(tmp_path):
    from mewcode.subagent.coordination import _Readers

    (tmp_path / "x.py").write_text("ok")
    readers = _Readers(default_registry(), {"find_files"})
    answer = await readers.execute(
        ToolContext(tmp_path), "find_files", {"path": None, "pattern": "*.py"}
    )
    assert not answer.is_error and "x.py" in readers.snippets[0]["excerpt"]


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("修复src/client.py和src/api.py的差异", ("src/client.py", "src/api.py")),
        (r"请检查前端\client.tsx与服务\api.go", ("前端/client.tsx", "服务/api.go")),
        ("检查用户.py与支付.py", ("用户.py", "支付.py")),
        (
            '审查"前端目录/接口 定义.ts"和"服务端/接口 定义.kt"',
            ("前端目录/接口 定义.ts", "服务端/接口 定义.kt"),
        ),
        ("请使用多智能体排查app.toml及config.yaml", ("app.toml", "config.yaml")),
        ("Review ./a.py, a.py and lib/b.cpp", ("a.py", "lib/b.cpp")),
        ("Review review.py and build.rs", ("review.py", "build.rs")),
        ("修改前端/main.ts和后端/main.go", ("前端/main.ts", "后端/main.go")),
        ("Compare server.ts with router.ts", ("server.ts", "router.ts")),
        ("Update backend.toml and config.yml", ("backend.toml", "config.yml")),
        ("检查 文件名.py 和 和平.py", ("文件名.py", "和平.py")),
    ],
)
def test_multilingual_task_file_extraction(prompt, expected):
    from mewcode.subagent.coordination import route

    plan = route(prompt)
    assert plan.preload and plan.tasks == expected


@pytest.mark.parametrize(
    "prompt",
    [
        r"请检查 ..\a.py 和 C:\project\b.py",
        "检查 https://example.org/a.py 和 /tmp/b.py",
        "检查 .git/a.py 和 b.py",
        "检查 a.py.bak 和 b.py",
        r"检查 src\a.py 和 src/a.py",
    ],
)
def test_do_not_guess_preloads_for_nonlocal_or_duplicate_targets(prompt):
    from mewcode.subagent.coordination import route

    assert not route(prompt).preload


async def test_one_round_reader_with_seed_uses_its_only_turn_for_findings(tmp_path):
    class OneShot(Probe):
        async def stream(self, messages, *, system=None, tools=None):
            if system == "lead":
                yield TextDelta("结论")
            else:
                self.worker_tools.append({tool.name for tool in tools or []})
                if tools:
                    yield ToolCallDone("extra", "read_file", {"path": "x.py"})
                else:
                    target = "x.py" if "1│left" in str(messages) else "y.py"
                    quote = "left" if target == "x.py" else "right"
                    yield TextDelta(
                        json.dumps(
                            {
                                "findings": [
                                    {
                                        "path": target,
                                        "line": 1,
                                        "quote": quote,
                                        "observation": "ok",
                                    }
                                ]
                            }
                        )
                    )
            yield Done("stop", None)

    (tmp_path / "x.py").write_text("left")
    (tmp_path / "y.py").write_text("right")
    model = OneShot()
    state, _, _ = await drive(tmp_path, model, text="审查 x.py 和 y.py", max_rounds=1)
    assert model.worker_tools == [set(), set()]
    assert all(
        w.verified_findings == 1 and w.status == "completed"
        for w in state.coordination.workers
    )


async def test_duplicate_search_cannot_move_investigation_after_each_result(tmp_path):
    class LookAgain(Probe):
        async def stream(self, messages, *, system=None, tools=None):
            if system == "lead":
                self.prompts.append((messages, {t.name for t in tools}))
                n = len(self.prompts)
                if n <= 2:
                    yield ToolCallDone(
                        str(n), "search_code", {"path": "x.py", "pattern": "missing"}
                    )
                elif n == 3:
                    yield ToolCallDone(str(n), "read_file", {"path": "y.py"})
                else:
                    yield TextDelta("没有修改")
            else:
                yield TextDelta('{"findings":[]}')
            yield Done("stop", None)

    (tmp_path / "x.py").write_text("left")
    (tmp_path / "y.py").write_text("right")
    model = LookAgain()
    _, _, conv = await drive(tmp_path, model, text="实现 x.py 和 y.py 的新功能")
    prompts = model.prompts
    assert len(prompts) == 4
    assert "tool_evidence" in str(prompts[0][0][0])
    for messages, _ in prompts[1:]:
        assert messages[0] == prompts[0][0][0]
        assert "tool_evidence" not in str(messages[-1])
    assert "重复" in str(prompts[2][0][-1])
    assert "search_code" not in prompts[2][1]
    assert "search_code" in prompts[3][1]
    assert "tool_evidence" not in str(conv.messages)


class CountedProbe(Probe):
    def __init__(self, budget):
        super().__init__()
        self.remaining_requests = budget

    async def stream(self, messages, *, system=None, tools=None):
        self.remaining_requests -= 1
        if system == "lead":
            self.prompts.append(str(messages[-1].content))
            if len(self.prompts) == 1:
                yield ToolCallDone(
                    "main",
                    "edit_file",
                    {"path": "x.py", "old_string": "first", "new_string": "second"},
                )
            else:
                yield TextDelta("汇总")
        else:
            yield TextDelta('{"findings":[]}')
        yield Done("stop", None)


async def test_reserve_lead_turn_and_validation_over_additional_readers(tmp_path):
    (tmp_path / "x.py").write_text("first")
    (tmp_path / "y.py").write_text("two")
    model = CountedProbe(2)
    state, _, _ = await drive(
        tmp_path, model, text="实现 x.py 和 y.py 的改动", max_rounds=1
    )
    assert model.remaining_requests == 0
    assert state.coordination.mode == "solo" and "预算" in state.coordination.reason
    assert not state.coordination.workers and len(model.prompts) == 2


async def test_budget_sufficient_for_readers_but_not_extra_review(tmp_path):
    (tmp_path / "x.py").write_text("first")
    (tmp_path / "y.py").write_text("two")
    model = CountedProbe(5)
    state, _, conv = await drive(
        tmp_path, model, text="实现 x.py 和 y.py 的改动", max_rounds=1
    )
    assert [w.role for w in state.coordination.workers] == ["research-1", "research-2"]
    assert model.remaining_requests == 1
    assert "完整读取" in model.prompts[0]
    assert "剩余 2" in model.prompts[1]
    assert "剩余 2" not in str(conv.messages)


@pytest.mark.parametrize(
    "tail", ["x" * 1300, "\n" * 100, "\napi_key='hidden-test-value'"]
)
async def test_excerpt_is_not_a_full_file_when_cropped_or_filtered(tmp_path, tail):
    (tmp_path / "x.py").write_text("first" + tail)
    (tmp_path / "y.py").write_text("two")
    model = Probe()
    await drive(tmp_path, model, text="实现 x.py 和 y.py 的改动", max_rounds=1)
    assert "完整读取" not in model.prompts[0]
    assert "部分内容" in model.prompts[0]
    assert "hidden-test-value" not in str(model.prompts)


@pytest.mark.parametrize(
    "text",
    [
        "审查 x.py 和 y.py 的改动",
        "检查 x.py 和 y.py 的实现，不要修改代码",
        "Review changes to x.py and y.py",
    ],
)
async def test_read_only_intent_never_receives_editing_nudge(tmp_path, text):
    (tmp_path / "x.py").write_text("first")
    (tmp_path / "y.py").write_text("two")
    model = Probe()
    await drive(tmp_path, model, text=text, max_rounds=1)
    assert "直接调用编辑工具" not in str(model.prompts)
    assert "统一修改相关文件" not in str(model.prompts)
    assert "仅输出调查结果" in str(model.prompts)


def test_failed_edit_and_failed_check_have_different_next_actions():
    from mewcode.agent.progress import TurnProgress
    from mewcode.providers.base import ToolUseBlock
    from mewcode.tools import ToolResult

    progress = TurnProgress()
    error = ToolResult("hidden-test-value", is_error=True, exit_code=1)
    progress.observe([ToolUseBlock("e", "edit_file", {})], {"e": error})
    assert "原文" in progress.hint(True)
    progress.observe([ToolUseBlock("t", "run_command", {})], {"t": error})
    assert "命令失败" in progress.hint(True)
    assert "hidden-test-value" not in progress.hint(True)
    progress.observe(
        [ToolUseBlock("t", "run_command", {})], {"t": ToolResult("ok", exit_code=0)}
    )
    assert "命令失败" not in progress.hint(True)
    assert not progress.hint(False)


@pytest.mark.parametrize(
    "request_text,mode",
    [
        ("实现只读模式和相关测试", "edit"),
        ("修复重试逻辑，失败时不得修改原数据", "edit"),
        ("新增调度器，不要修改配置文件", "edit"),
        ("实现列表排序。请先不要改动任何代码。", "review"),
        ("帮我审查最近的修改，只读", "review"),
        ("Review this proposed fix to session handling", "review"),
        ("Implement a read-only view over the store", "edit"),
        ("Review migration and then implement the fix", "edit"),
        ("How would you implement the new API?", "neutral"),
        ("请在当前仓库中实际修复导入异常，保留原有行为。", "edit"),
        ("帮我在 src/jobs/ 下新增一个任务分配器", "edit"),
        ("请你在这个项目里直接实现持久化", "edit"),
        ("请在介绍里解释怎样修复这个问题", "neutral"),
        ("请在新分支先不要修改代码", "review"),
        ("请在项目中不要更改任何文件", "review"),
        ("请你在这个项目里先给方案，等我确认后再实现", "review"),
        ("请在文档中说明如何实现搜索", "neutral"),
        ("请在仓库中分析修复方案，等我确认后实施", "review"),
        ("只需要解释为什么要修复。", "neutral"),
        ("Please implement a fix after I approve the plan", "review"),
    ],
)
def test_intent_distinguishes_task_constraints_from_editor_instructions(
    request_text, mode
):
    from mewcode.subagent.coordination import _work_mode

    assert _work_mode(request_text) == mode


def test_last_request_does_not_ask_for_more_tools():
    from mewcode.agent.progress import TurnProgress

    progress = TurnProgress(read_rounds=3)
    assert "直接调用" not in progress.hint(True, 1)


async def test_no_repair_is_promised_without_enough_calls_for_delivery(
    tmp_path, monkeypatch
):
    from mewcode.agent.events import VerificationOut
    from mewcode.subagent.coordination import Collaboration

    (tmp_path / "x.py").write_text("first")
    (tmp_path / "y.py").write_text("two")
    model = CountedProbe(5)
    prompt = "实现 x.py 和 y.py 的改动"
    cfg = config()
    context = ToolContext(tmp_path)
    conv = Conversation()
    conv.add("user", prompt)
    registry = default_registry()
    loop = AgentLoop(
        model,
        registry,
        context,
        collaboration=Collaboration(cfg, prompt),
        verification_commands=("test",),
    )

    async def failed(workspace):
        yield VerificationOut("test", "failed", 1, "failed", str(workspace))

    monkeypatch.setattr(loop, "_verify", failed)
    try:
        result = [
            e async for e in loop.run(conv, system="lead", tools=registry.specs())
        ]
    finally:
        await context.session.aclose()
    assert result[-1].reason == "verification_failed"
    assert len(model.prompts) == 2
    assert model.remaining_requests == 1


class BatchReviewProbe(Probe):
    def __init__(self, batch):
        super().__init__()
        self.batch = iter(batch)
        self.worker_prompts = []

    async def stream(self, messages, *, system=None, tools=None):
        if system == "lead":
            self.prompts.append(str(messages[-1].content))
            target = next(self.batch, None)
            if target:
                yield ToolCallDone(
                    str(len(self.prompts)),
                    "write_file",
                    {"path": target, "content": "fixed = True"},
                )
            else:
                yield TextDelta("已改")
        else:
            self.worker_prompts.append(str(messages[-1].content))
            yield TextDelta('{"findings":[]}')
        yield Done("stop", None)


async def test_review_consumes_complete_batch_and_limits_evidence(tmp_path):
    for file in ("a.py", "b.py"):
        (tmp_path / file).write_text("fixed = False")
    model = BatchReviewProbe(["a.py", "b.py"])
    state, _, _ = await drive(
        tmp_path, model, text="修改 a.py 和 b.py 的初始化逻辑", max_rounds=1
    )
    assert len(state.coordination.workers) == 3
    assert '"role": "review"' not in model.prompts[1]
    assert '"role": "review"' in model.prompts[2]
    assert model.worker_prompts[-1].count("│fixed = True") == 2
    assert all("最多 2 条" in request for request in model.worker_prompts)
    assert "无问题" in model.worker_prompts[-1]


async def test_no_review_of_partial_change_in_middle_of_an_edit(tmp_path):
    for file in ("a.py", "b.py"):
        (tmp_path / file).write_text("fixed = False")
    model = BatchReviewProbe(["a.py", "a.py"])
    state, _, _ = await drive(
        tmp_path, model, text="实现 a.py 和 b.py 的改动", max_rounds=1
    )
    assert len(state.coordination.workers) == 2
    assert all('"role": "review"' not in request for request in model.prompts)


def test_exit_status_and_last_delivery_take_priority_over_tool_advice():
    from mewcode.agent.progress import TurnProgress
    from mewcode.tools import ToolResult

    progress = TurnProgress()
    check = ToolCallDone("v", "run_command", {"command": "check"})
    progress.observe([check], {"v": ToolResult("Error", executed=True, exit_code=1)})
    assert "命令失败" in progress.hint(True, 2)
    assert "调用编辑工具" in progress.hint(True, 2)
    assert "调用编辑工具" not in progress.hint(True, 1)
    assert "调用编辑工具" not in progress.hint(False, 2)


@pytest.mark.parametrize(
    "prompt,options,reminded",
    [
        ("请在项目中修复缓存键", {}, True),
        ("修复重试逻辑", {}, True),
        ("请在项目中调查缓存键", {}, False),
        ("修复重试逻辑", {"mode": "off"}, False),
    ],
)
async def test_solo_edits_get_budget_guidance_without_dispatch(
    tmp_path, prompt, options, reminded
):
    (tmp_path / "x.py").write_text("first")
    model = CountedProbe(2)
    state, _, conv = await drive(tmp_path, model, text=prompt, **options)
    assert not state.coordination.workers
    assert len(model.prompts) == 2
    assert ("剩余 1" in model.prompts[-1]) == reminded
    assert "剩余 1" not in str(conv.messages)


async def test_lead_mode_retains_progress_and_prevents_delegation(tmp_path):
    from mewcode.subagent.coordination import Collaboration

    task = "请修改 app.py、core.py 两个模块"
    model = Probe()
    turn, _, _ = await drive(tmp_path, model, task, mode="lead")
    assert turn.coordination.mode == "solo"
    assert turn.coordination.block_delegation
    assert not turn.coordination.workers and model.peak == 0
    cfg = config()
    cfg.collaboration = cfg.collaboration.model_copy(update={"mode": "lead"})
    collab = Collaboration(cfg, task)
    reg = default_registry()
    ctx = ToolContext(tmp_path, turn=turn)
    await collab.plan(model, reg, ctx, reg.specs())
    assert collab.tracks_progress
    assert not collab.reconsider
    await ctx.session.aclose()


@pytest.mark.parametrize("source", ["read_file", "search_code", "find_files", "miss"])
async def test_last_round_reports_only_when_source_evidence_exists(tmp_path, source):
    (tmp_path / "task.py").write_text(
        "def process(item):\n    return item\n", encoding="utf-8"
    )
    closing = source in {"read_file", "search_code"}

    class FinalRound:
        def __init__(self):
            self.attempts = []
            self.conclusions = []
            self.lead = ""

        async def stream(self, messages, *, system=None, tools=None):
            if system == "lead":
                self.lead = str(messages)
                yield TextDelta("工作结束")
            elif not tools:
                self.conclusions.append(str(messages))
                yield TextDelta(
                    json.dumps(
                        {
                            "findings": [
                                {
                                    "path": "task.py",
                                    "line": 1,
                                    "quote": "def process(item):",
                                    "observation": "有可核验入口",
                                },
                                {
                                    "path": "missing.py",
                                    "line": 1,
                                    "quote": "process",
                                    "observation": "不存在的发现",
                                },
                            ]
                        },
                        ensure_ascii=False,
                    )
                )
            else:
                self.attempts.append(str(messages))
                method, args = {
                    "read_file": ("read_file", {"path": "task.py"}),
                    "search_code": ("search_code", {"pattern": "process"}),
                    "find_files": ("find_files", {"pattern": "*.py"}),
                    "miss": ("search_code", {"pattern": "absent"}),
                }[source]
                yield ToolCallDone("read", method, args)
            yield Done("stop", {"input_tokens": 5, "output_tokens": 7})

    model = FinalRound()
    state, _, conv = await drive(tmp_path, model, workers=2, max_rounds=2)
    assert len(model.attempts) + len(model.conclusions) == 4
    assert len(model.conclusions) == (2 if closing else 0)
    assert len(state.coordination.workers) == 2
    for worker in state.coordination.workers:
        assert worker.tokens == 24
        assert worker.tool_count == (1 if closing else 2)
        assert worker.verified_findings == int(closing)
        assert worker.status == ("completed" if closing else "max_iterations")
    assert ("有可核验入口" in model.lead) == closing
    assert "不存在的发现" not in model.lead
    assert "有可核验入口" not in str(conv.messages)
    assert all("def process" in m and "findings" in m for m in model.conclusions)


def test_search_quotes_need_a_literal_location_and_cannot_borrow_the_next_line():
    from mewcode.subagent.coordination import _Readers
    from mewcode.tools import ToolResult

    readers = _Readers(default_registry(), {"search_code"})
    readers.record(
        "search_code",
        {"pattern": "thing"},
        ToolResult(
            "src\\api.py:28: def thing():\nsrc\\api.py:29:     return 10\n"
            "无匹配（pattern=other）\n同名声明提示（非正则命中）：src/other.py:31"
        ),
    )
    found = readers.verified(
        json.dumps(
            {
                "findings": [
                    {"path": path, "line": line, "quote": quote, "observation": "说明"}
                    for path, line, quote in (
                        ("src/api.py", 28, "thing()"),
                        ("src/api.py", 28, "return 10"),
                        ("src/api.py", 29, "thing"),
                        ("src/other.py", 31, "thing"),
                        ("src/api.py", 28, "thing()"),
                    )
                ]
            }
        )
    )
    assert len(found) == 1 and found[0]["path"] == "src/api.py"


@pytest.mark.parametrize("rounds", [1, 2])
async def test_review_uses_edited_lines_and_finishes_within_budget(tmp_path, rounds):
    source = [f"value_{i} = {i}" for i in range(1, 800)]
    file = tmp_path / "task.py"
    file.write_text("\n".join(source), encoding="utf-8")
    source[150] = "first_edit = 1"
    source[410] = "middle_edit = 3"
    source[717] = "second_edit = 2"
    (tmp_path / "use.py").write_text("caller = 1", encoding="utf-8")

    class Reviewer:
        def __init__(self):
            self.lead = []
            self.review = []

        async def stream(self, messages, *, system=None, tools=None):
            user = str(messages)
            if system == "lead":
                self.lead.append(user)
                if len(self.lead) == 1:
                    yield ToolCallDone(
                        "write",
                        "write_file",
                        {"path": "task.py", "content": "\n".join(source)},
                    )
                else:
                    yield TextDelta("已修改")
            elif "独立复核" not in user:
                yield TextDelta("无需补查")
            elif tools:
                self.review.append(user)
                yield ToolCallDone("extra", "read_file", {"path": "use.py"})
            else:
                self.review.append(user)
                yield TextDelta(
                    '{"findings":[{"path":"task.py","line":718,'
                    '"quote":"second_edit = 2","observation":"确认第二处变更"}]}'
                )
            yield Done("stop", {"input_tokens": 5, "output_tokens": 10})

    model = Reviewer()
    state, _, _ = await drive(tmp_path, model, max_rounds=rounds)
    assert len(model.review) == rounds
    for prompt in model.review:
        assert "151│first_edit = 1" in prompt and "718│second_edit = 2" in prompt
        assert "1│value_1 = 1" not in prompt
    if rounds > 1:
        assert "1│caller = 1" in model.review[-1]
    worker = state.coordination.workers[-1]
    assert worker.role == "review" and worker.status == "completed"
    assert worker.verified_findings == 1
    assert worker.tokens == rounds * 15 and worker.tool_count == rounds + 2
    assert "确认第二处变更" in model.lead[-1]
    assert "回归通过" in model.lead[-1] and "实际路径" in model.lead[0]


def test_review_offsets_cover_deletion_and_ignore_line_ending_changes(tmp_path):
    from mewcode.turn import TurnState

    root = tmp_path.resolve()
    rows = [f"entry({i})" for i in range(120)]
    state = TurnState()
    state.remember(
        root,
        root / "mod.py",
        "\r\n".join(rows).encode(),
        "\n".join(rows[:-1]).encode(),
    )
    offsets = state.changes[0].review_offsets()
    assert len(offsets) == 1
    assert 110 < offsets[0] <= 119


async def test_implementation_review_sees_full_edit_before_verification(
    tmp_path, monkeypatch
):
    from mewcode.agent.events import VerificationOut
    from mewcode.subagent.coordination import Collaboration

    text = "请在本仓库实际修复前端、后端和数据库不一致的问题，补回归测试"
    reg = default_registry()
    ctx = ToolContext(tmp_path)
    model = BatchReviewProbe(["first.py", "second.py"])
    conv = Conversation()
    conv.add("user", text)
    loop = AgentLoop(
        model,
        reg,
        ctx,
        collaboration=Collaboration(config(), text),
        verification_commands=("test",),
    )

    async def verify(workspace):
        yield VerificationOut("test", "passed", 0, "passed", str(workspace))

    monkeypatch.setattr(loop, "_verify", verify)
    try:
        events = [e async for e in loop.run(conv, system="lead", tools=reg.specs())]
    finally:
        await ctx.session.aclose()
    assert events[-1] == AgentDone("completed")
    assert sum(w.role == "review" for w in ctx.turn.coordination.workers) == 1
    assert model.worker_prompts[-1].count("│fixed = True") == 2
    assert "独立复核" in model.worker_prompts[-1]
    assert not any('"role": "review"' in msg for msg in model.prompts)


async def test_review_does_not_expose_edited_text_without_read_access(tmp_path):
    from mewcode.subagent.coordination import _Readers

    registry = default_registry()
    readers = _Readers(registry, {"search_code"})
    (tmp_path / "limit.py").write_text("hidden = 1", encoding="utf-8")
    ctx = ToolContext(tmp_path)
    try:
        count = await readers.seed(ctx, ["limit.py"], offsets={"limit.py": (1,)})
        assert count == 0 and not readers.paths and not readers.snippets
    finally:
        await ctx.session.aclose()
