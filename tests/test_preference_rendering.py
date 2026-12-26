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
