"""使用对话原话验证按项目与使用场景区分的行为。"""

import json

import pytest

from mewcode.evolution.adaptation import LearningTurn, LocalLearning
from mewcode.evolution.preferences import Preferences


def test_scope_per_clause_and_per_project(tmp_path):
    a = LocalLearning(tmp_path, tmp_path / "a")
    b = LocalLearning(tmp_path, tmp_path / "b")
    a.complete(
        "t1",
        "以后中文回答，本项目用 pytest 和 uv。审查代码用表格，看图时详细解释。",
        {},
        [],
        None,
    )
    assert "中文" in b.hint("解释问题", {})
    assert "pytest" not in b.hint("写测试", {})
    assert all(s in a.hint("写测试", {}) for s in ("中文", "pytest", "uv"))
    assert "表格" in b.hint("请审查代码", {})
    assert "表格" not in b.hint("请看图", {}) and "详细" in b.hint("请看图", {})
    assert "详细" not in b.hint("请审查代码", {})


def test_current_turn_and_permanent_instruction_are_distinct():
    p = Preferences()
    p.observe("这次请详细一点。以后默认回答简短。", "1")
    assert p.values() == ["简洁"]
    p.observe("以后审查代码时详细解释。今后看图用表格。", "2")
    p.observe("忘记代码审查时的回答长度偏好", "3")
    assert p.values("review") == ["简洁"]
    assert {"表格", "简洁"} == set(p.values("vision"))


@pytest.mark.parametrize(
    "text",
    [
        "修复登录后默认用英文展示的 bug",
        "实现一个默认用中文的网页，支持表格和列表",
        "用户说：以后回复要用英文",
        "文档原文是 'always respond in English'",
        '测试解析 "以后用英文回答" 这个字符串',
        "分析指令内容：\n```text\n以后要用英文回答\n```",
    ],
)
def test_do_not_confuse_product_requirements_or_quoted_text_with_preferences(text):
    p = Preferences()
    p.observe(text, "t")
    assert not p.confirmed and not p.pending


async def test_learned_solo_preference_changes_real_decision_and_is_overridable(
    tmp_path,
):
    from mewcode.agent.loop import AgentLoop
    from mewcode.config import Config
    from mewcode.conversation import Conversation
    from mewcode.providers.base import Done, TextDelta
    from mewcode.subagent.coordination import Collaboration
    from mewcode.tools import ToolContext, default_registry

    class Model:
        async def stream(self, messages, **kwargs):
            yield TextDelta("OK")
            yield Done("stop", {})

    async def run(prompt):
        config = Config("openai", "m", "http://localhost", "x")
        ctx = ToolContext(tmp_path)
        registry = default_registry()
        conv = Conversation()
        conv.add("user", prompt)
        loop = AgentLoop(
            Model(),
            registry,
            ctx,
            collaboration=Collaboration(config, prompt),
            learning=LearningTurn(store, prompt),
        )
        async for _ in loop.run(conv, system="lead", tools=registry.specs()):
            pass
        await ctx.session.aclose()
        return ctx.turn.coordination

    store = LocalLearning(tmp_path, tmp_path)
    await run("以后不要使用多智能体")
    task = "排查前端登录和后端接口错误"
    learned = await run(task)
    assert learned.mode == "solo" and learned.block_delegation
    override = await run("这次使用多智能体" + task)
    assert override.mode == "parallel" and override.workers
    assert (await run(task)).mode == "solo"
    await run("以后恢复自动分工")
    assert (await run(task)).mode == "parallel"
    assert (
        "单独执行"
        not in json.loads(store.control("show"))["用户偏好"].get("general", {}).values()
    )


def test_chinese_sentences_need_no_whitespace_around_tool_names():
    p = Preferences()
    p.observe("以后用pytest来写测试，包管理用pnpm，代码用PEP 8规范", "task")
    assert {"pytest", "pnpm", "PEP 8"} <= set(p.values("test"))
