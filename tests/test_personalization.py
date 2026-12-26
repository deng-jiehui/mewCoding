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


def test_forget_local_format_does_not_erase_global_style_or_task_words(tmp_path):
    a = LocalLearning(tmp_path, tmp_path / "a")
    b = LocalLearning(tmp_path, tmp_path / "b")
    a.complete("one", "以后用表格汇报，代码用中文注释", {}, [], True)
    a.complete("two", "本项目以后改用分点，代码用英文注释", {}, [], True)
    text = "修复注释处理逻辑。请忘记本项目的格式偏好。"
    assert "分点" in a.hint("继续", {})
    assert "分点" not in a.hint(text, {})
    assert "表格" in a.hint(text, {})
    a.complete("three", text, {}, [], True)
    assert "表格" in a.hint("继续", {}) and "英文注释" in a.hint("继续", {})
    assert "表格" in b.hint("继续", {}) and "中文注释" in b.hint("继续", {})


@pytest.mark.parametrize(
    "text",
    [
        "不要忘记我的回答格式偏好",
        "帮我实现忘掉格式偏好的按钮",
        "我忘记格式偏好怎么设置了",
        "忘记格式偏好会影响其他项目吗？",
        "清除偏好时需要刷新设置页",
        "清除格式化规则的缓存",
        "解释为什么程序会忘记格式偏好",
        "引用原文是：忘记格式偏好",
    ],
)
def test_mentions_of_forgetting_do_not_reset_preferences(text):
    p = Preferences()
    p.observe("我喜欢表格形式", "first")
    p.observe(text, "second")
    assert p.values() == ["表格"]


def test_forget_takes_effect_before_reply_and_keeps_unrelated_review_order():
    p = Preferences()
    p.observe("审查代码时我喜欢按严重程度排序，简洁回答", "first")
    text = "忘记代码审查时的回答长度偏好"
    assert "简洁" not in p.hint(text)
    assert "简洁" in p.hint("审查代码")
    p.observe(text, "second")
    assert p.values("review") == ["按严重程度排序"]


async def test_explicit_forget_survives_an_interrupted_unrelated_edit(tmp_path):
    store = LocalLearning(tmp_path, tmp_path / "repo")
    store.complete("a", "本项目以后不要使用多智能体，分点汇报", {}, [], True)
    turn = LearningTurn(store, "忘掉本项目的分工偏好。修复接口实现。")
    await turn.refresh()
    assert not turn.prefer_solo
    await turn.finish(None, "cancelled")
    hint, solo = store.guidance("修复接口实现", {})
    assert not solo and "分点" in hint
