"""自动协作的验收与技能学习边界。"""

import pytest

from mewcode.agent.events import TextOut
from mewcode.agent.loop import AgentLoop
from mewcode.config import Config
from mewcode.conversation import Conversation
from mewcode.providers.base import Done, TextDelta, ToolCallDone
from mewcode.subagent.coordination import Collaboration
from mewcode.tools import Tool, ToolContext, ToolResult, default_registry

TASK = "开发前端、后端接口和回归测试"


class Check(Tool):
    name = "run_command"

    async def run(self, ctx, **kwargs):
        passed = (ctx.cwd / "a.py").read_text() == "correct"
        return ToolResult(
            "pass" if passed else "AssertionError: wrong format\napi_key=private-value",
            exit_code=0 if passed else 1,
            executed=True,
        )


class Coding:
    def __init__(self, fix):
        self.calls = 0
        self.fix = fix
        self.feedback = ""

    async def stream(self, messages, *, system, tools):
        if system != "lead":
            yield TextDelta("未读取证据，无法确认")
        else:
            self.calls += 1
            if self.calls == 1:
                yield ToolCallDone(
                    "1", "write_file", {"path": "a.py", "content": "bad"}
                )
            elif self.calls == 2:
                yield TextDelta("提前宣布已通过")
            elif self.calls == 3 and self.fix:
                self.feedback = str(messages[-1].content)
                yield ToolCallDone(
                    "2", "write_file", {"path": "a.py", "content": self.fix}
                )
            else:
                yield TextDelta("已处理")
        yield Done("stop", None)


@pytest.mark.parametrize(
    "fix,reason,count",
    [
        ("correct", "completed", 2),
        ("still wrong", "verification_failed", 2),
        (None, "verification_failed", 1),
    ],
)
@pytest.mark.parametrize("task", [TASK, "请修复 a.py 的格式错误"])
async def test_failed_checks_trigger_one_bounded_repair(
    tmp_path, fix, reason, count, task
):
    reg = default_registry()
    reg.register(Check())
    ctx, model, conv = ToolContext(tmp_path), Coding(fix), Conversation()
    conv.add("user", task)
    cfg = Config("openai", "m", "http://example.org", "x")
    loop = AgentLoop(
        model,
        reg,
        ctx,
        collaboration=Collaboration(cfg, task),
        verification_commands=("check",),
        verification_trusted=True,
    )
    events = [e async for e in loop.run(conv, system="lead", tools=reg.specs())]
    assert events[-1].reason == reason
    assert len(ctx.turn.verification) == count
    assert all("提前宣布" not in e.text for e in events if isinstance(e, TextOut))
    assert model.calls <= 4
    if fix:
        assert "调用编辑工具" in model.feedback
        assert "不要粘贴" in model.feedback
        assert "无权" in model.feedback
        assert (
            "AssertionError" in model.feedback and "private-value" not in model.feedback
        )
    assert "private-value" not in str(conv.messages)
    await ctx.session.aclose()


async def test_skill_restriction_applies_before_next_tool_in_same_turn(tmp_path):
    from mewcode.skills.loader import scan_layers
    from mewcode.skills.manager import SkillManager
    from mewcode.skills.tool import SkillTool

    reg = default_registry()
    (tmp_path / "inspect.md").write_text(
        "---\nname: inspect\ndescription: inspect\ntools: [read_file]\n---\n查看",
        encoding="utf-8",
    )
    known = {s.name for s in reg.specs()} | {"skill"}
    index, errors = scan_layers([("user", tmp_path)], known)
    cfg = Config("openai", "m", "http://example.org", "x")
    manager = SkillManager(reg, cfg, None, Conversation(), index, errors, known)
    reg.register(SkillTool(manager))
    ctx = ToolContext(tmp_path)
    assert not (await reg.execute(ctx, "skill", {"name": "inspect"})).is_error
    write = await reg.execute(ctx, "write_file", {"path": "oops", "content": "x"})
    assert write.is_error and not (tmp_path / "oops").exists()


def test_human_rejection_overrules_green_checks_and_quarantines_recipe(tmp_path):
    from mewcode.evolution.adaptation import LocalLearning

    store = LocalLearning(tmp_path, tmp_path)
    skill = {"workflow-fix": "1"}
    for i in range(3):
        store.complete(str(i), f"修复 {i}", skill, ["read_file", "edit_file"], True)
    assert "技能经验" in store.hint("修复", skill)
    store.control("bad")
    assert not store.hint("修复", skill)


def test_skill_candidate_can_be_replaced_by_better_supported_recipe():
    from mewcode.evolution.adaptation import Recipe

    r = Recipe()
    for i in range(2):
        r.observe(str(i), ["search_code", "read_file"], True)
    for i in range(3):
        r.observe("other" + str(i), ["find_files", "read_file"], True)
    assert r.stage == "active" and "find_files" in r.hint()
    assert "search_code" not in r.hint()


def test_distinct_conventions_and_multiple_scopes_in_one_message():
    from mewcode.evolution.preferences import Preferences

    p = Preferences()
    p.observe(
        "以后用英文回答，注释用中文，Python 遵守 PEP8。审查代码时按严重程度排序并标注行号。",
        "a",
    )
    assert {"英文", "中文注释", "PEP 8"} <= set(p.values())
    assert "标出文件和行号" not in p.values()
    assert {"按严重程度排序", "标出文件和行号"} <= set(p.values("review"))
    p.observe("以后不用英文了，改用中文回答", "b")
    assert "中文" in p.values() and "英文" not in p.values()


def test_repeated_instruction_in_review_does_not_change_regular_answers():
    from mewcode.evolution.preferences import Preferences

    p = Preferences()
    p.observe("代码审查请用表格", "a")
    p.observe("审查代码用表格展示", "b")
    assert p.values("review") == ["表格"] and not p.values()
    p.observe("以后不再用表格审查代码", "c")
    assert not p.values("review")


async def test_solo_request_also_prevents_model_from_delegating_through_skill(tmp_path):
    from mewcode.skills.loader import scan_layers
    from mewcode.skills.manager import SkillManager
    from mewcode.skills.tool import SkillTool
    from mewcode.turn import TurnState

    reg = default_registry()
    (tmp_path / "external.md").write_text(
        "---\nname: external\ndescription: delegate\nmode: fork\n---\n复核",
        encoding="utf-8",
    )
    known = {s.name for s in reg.specs()} | {"skill"}
    index, errors = scan_layers([("user", tmp_path)], known)
    assert not errors and index["external"].mode == "fork"
    cfg = Config("openai", "m", "http://example.org", "x")
    manager = SkillManager(reg, cfg, None, Conversation(), index, errors, known)
    reg.register(SkillTool(manager))
    ctx = ToolContext(tmp_path, turn=TurnState())
    ctx.turn.coordination.block_delegation = True
    output = await reg.execute(ctx, "skill", {"name": "external"})
    assert output.is_error and not manager.active_names()


async def test_first_real_command_allows_review_of_implementation_subset(tmp_path):
    class Run(Coding):
        async def stream(self, messages, *, system, tools):
            if system == "lead" and self.calls == 1:
                self.calls += 1
                yield ToolCallDone("check", "run_command", {"command": "check"})
                yield Done("stop", None)
                return
            if system == "lead":
                self.feedback = str(messages[-1].content)
            async for event in super().stream(messages, system=system, tools=tools):
                yield event

    model = Run(None)
    reg = default_registry()
    reg.register(Check())
    text = "修复 a.py 和 b.py 的联动，按需改动"
    for name in ("a.py", "b.py"):
        (tmp_path / name).write_text("initial")
    ctx, conv = ToolContext(tmp_path), Conversation()
    conv.add("user", text)
    cfg = Config("openai", "m", "http://example.org", "x")
    loop = AgentLoop(model, reg, ctx, collaboration=Collaboration(cfg, text))
    try:
        events = [e async for e in loop.run(conv, system="lead", tools=reg.specs())]
    finally:
        await ctx.session.aclose()
    assert events[-1].reason == "completed"
    assert '"role": "review"' in model.feedback
    assert len(ctx.turn.coordination.workers) == 3


async def test_partial_change_gets_a_final_review_before_trusted_validation(tmp_path):
    class Review(Coding):
        async def stream(self, messages, *, system, tools):
            if system == "lead":
                self.calls += 1
                if self.calls == 1:
                    yield ToolCallDone(
                        "w", "write_file", {"path": "a.py", "content": "correct"}
                    )
                elif self.calls == 2:
                    yield TextDelta("忽略遗漏")
                else:
                    self.feedback = str(messages[-1].content)
                    yield TextDelta("已确认复核意见")
            elif "独立复核" in str(messages[-1].content):
                yield TextDelta(
                    '{"findings":[{"path":"a.py","line":1,"quote":"correct",'
                    '"observation":"符号可能未定义"}]}'
                )
            else:
                yield TextDelta('{"findings":[]}')
            yield Done("stop", None)

    reg = default_registry()
    reg.register(Check())
    ctx, model, conv = ToolContext(tmp_path), Review(None), Conversation()
    for name in ("a.py", "b.py"):
        (tmp_path / name).write_text("initial")
    prompt = "修改 a.py 和 b.py 的调用契约，保持兼容"
    conv.add("user", prompt)
    cfg = Config("openai", "m", "http://example.org", "x")
    loop = AgentLoop(
        model,
        reg,
        ctx,
        collaboration=Collaboration(cfg, prompt),
        verification_commands=("check",),
    )
    try:
        events = [e async for e in loop.run(conv, system="lead", tools=reg.specs())]
    finally:
        await ctx.session.aclose()
    assert len(ctx.turn.coordination.workers) == 3
    assert len(ctx.turn.verification) == 1
    assert "符号可能未定义" in model.feedback
    assert events[-1].reason == "completed"
    assert [e.text for e in events if isinstance(e, TextOut)] == ["已确认复核意见"]
