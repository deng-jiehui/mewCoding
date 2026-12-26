"""从确认的展示偏好生成明确的答复要求，用户当轮的输出契约优先。"""

import pytest

from mewcode.evolution.preferences import Preferences


def table():
    pref = Preferences()
    pref.update("general", {"format": "表格", "length": "详细", "tests": "pytest"})
    return pref


@pytest.mark.parametrize(
    "style, cue",
    [("表格", "表头"), ("分点", "- "), ("段落", "自然段")],
)
def test_actionable_hint_is_scoped_to_the_final_answer(style, cue):
    pref = table()
    pref.update("review", {"format": style})
    hint = pref.hint("审查代码里的服务层")
    assert style in hint and cue in hint and "最终答复" in hint
    assert "用户习惯" in hint and "pytest" in hint
    assert "服务层" not in hint
    assert "表头" in pref.hint("帮我继续处理")


@pytest.mark.parametrize(
    "prompt",
    [
        "这次只输出 JSON",
        "只返回补丁，不要解释",
        "仅回复一个数字",
        "用 YAML 格式回答",
        "请直接给出代码，不要解释",
        "Reply with JSON only",
        "Only output the diff.",
        "Respond in CSV.",
        "Return only the path.",
        "修复导出，最终答复只给出修改后的文件",
    ],
)
def test_one_shot_output_contract_does_not_reset_or_apply_prose_defaults(prompt):
    pref = table()
    hint = pref.hint(prompt)
    assert "表格" not in hint and "详细" not in hint
    assert "pytest" in hint
    assert "表头" in pref.hint("继续")


@pytest.mark.parametrize(
    "prompt",
    [
        "修复导出 CSV 的接口，支持 YAML",
        "修改 API 使它只返回 JSON",
        "实现后端导出功能，接口只返回 JSON",
        "Fix the API to return only JSON.",
        "Update the API, it should only output JSON",
    ],
)
def test_output_of_a_product_is_not_an_assistant_style_override(prompt):
    assert "表头" in table().hint(prompt)


def test_one_off_style_and_retraction_suppress_the_persistent_template():
    pref = table()
    assert "表头" not in pref.hint("本次用分点汇报")
    assert "表头" not in pref.hint("请忘记格式偏好")
    assert "表头" in pref.hint("后续工作")
    assert not pref.hint("这次不要记忆")


@pytest.fixture
def learned_workflow(tmp_path):
    from mewcode.evolution.adaptation import LearningTurn, LocalLearning

    store = LocalLearning(tmp_path, tmp_path)
    skills = {"review": "7"}
    for i in range(3):
        store.complete(
            str(i), f"评审模块 {i}", skills, ["read_file", "search_code"], True
        )
    assert "技能经验" in store.hint("评审", skills)

    class Active:
        def active_versions(self):
            return skills

    async def render(request):
        turn = LearningTurn(store, request, Active())
        await turn.refresh()
        assert "本轮明确要求" not in turn.feedback
        return turn.reminder()

    return render


@pytest.mark.parametrize(
    "request_text,cue",
    [
        ("评审业务入口。最后请用表格汇报发现。", "表头"),
        ("评审。以后改用分点回复检查结果。", "- "),
        ("这次请用段落形式回答。", "自然段"),
        ("Review the module. Please reply in bullet points.", "- "),
    ],
)
async def test_learned_steps_preserve_this_turns_explicit_report(
    learned_workflow, request_text, cue
):
    text = await learned_workflow(request_text)
    assert "技能经验" in text and "最终答复" in text and cue in text
    assert "用户习惯" not in text and "业务入口" not in text
    assert "最终答复" not in await learned_workflow("继续评审")


@pytest.mark.parametrize(
    "request_text",
    [
        "修改 API，用表格形式输出内容。",
        "实现客服用表格回复的功能。",
        "不要用表格回复。",
        "忘掉用表格汇报的偏好。",
        "请用表格汇报，最后只返回 JSON。",
        "评审。请用段落形式回答。请用表格汇报。",
        "用户说请用分点回复。",
        "请用表格汇报吗？",
        "Translate: please reply in bullet points.",
        "这次请用表格汇报。不要记住这些内容。",
    ],
)
async def test_skill_cannot_infer_a_template_from_ambiguous_text(
    learned_workflow, request_text
):
    assert "最终答复" not in await learned_workflow(request_text)
