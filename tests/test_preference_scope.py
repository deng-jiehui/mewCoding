"""区分用户的长期表达要求、项目范围和本轮代码任务。"""

import pytest

from mewcode.evolution.adaptation import LocalLearning
from mewcode.evolution.preferences import Preferences


def test_project_instructions_follow_neighboring_sentences_not_the_next_work_item(
    tmp_path,
):
    store = LocalLearning(tmp_path, tmp_path / "app")
    other = LocalLearning(tmp_path, tmp_path / "other")
    text = "本项目以后用表格汇报。回答要简洁。修复英文按钮。"
    store.complete("a", text, {}, [], True)
    assert not other.hint("继续", {})
    hint = store.hint("继续", {})
    assert "表格" in hint and "简洁" in hint and "英文" not in hint


def test_explicit_new_global_scope_can_end_a_project_request(tmp_path):
    store = LocalLearning(tmp_path, tmp_path / "app")
    other = LocalLearning(tmp_path, tmp_path / "other")
    text = "本仓库以后用分点汇报。所有项目都用中文回答。"
    store.complete("a", text, {}, [], True)
    assert "中文" in other.hint("继续", {}) and "分点" not in other.hint("继续", {})
    assert "分点" in store.hint("继续", {})


@pytest.mark.parametrize(
    "text",
    [
        "以后用中文回答。请修改英文按钮。",
        "以后用中文回答，修复英文表格导出。",
        "修复英文表格导出，以后用中文回答。",
        "Always answer in Chinese. Please fix the English table labels.",
    ],
)
def test_feature_description_cannot_rewrite_an_explicit_preference(text):
    prefs = Preferences()
    prefs.observe(text, "1")
    assert prefs.values() == ["中文"]


def test_existing_language_survives_incidental_request_terms():
    prefs = Preferences()
    prefs.observe("今后用中文回答", "1")
    assert "中文" in prefs.hint("修改英文登录界面")
    assert "中文" not in prefs.hint("修改英文登录界面，这次用英文回答")


def test_failed_validation_can_keep_explicit_format_without_promoting_skill(tmp_path):
    store = LocalLearning(tmp_path, tmp_path / "app")
    count = {"workflow-fix": "1"}
    store.complete(
        "a",
        "修复应用。本项目以后用表格汇报。",
        count,
        ["read_file", "edit_file"],
        False,
    )
    assert "表格" in store.hint("继续", count)
    assert "技能经验" not in store.hint("继续", count)
    assert not LocalLearning(tmp_path, tmp_path / "other").hint("继续", count)
    with store._state() as (_, project):
        assert not project.recipes["workflow-fix@1"].support
    for event in ["b", "c"]:
        store.complete(event, "回答太啰嗦了", {}, [], False)
    assert "简洁" not in store.hint("继续", {})


@pytest.mark.parametrize(
    "text",
    [
        "这次用英文回答",
        "原文是“以后用英文”",
        "密钥无效，以后用英文",
        "以后用英文，不要记住",
    ],
)
def test_failed_verification_never_confirms_private_or_incidental_inputs(
    tmp_path, text
):
    store = LocalLearning(tmp_path, tmp_path)
    store.complete("a", text, {}, [], False)
    assert not store.hint("继续", {})


@pytest.mark.parametrize(
    "text",
    [
        "修复英文按钮，默认用中文回答",
        "默认用中文回答，这次用英文",
        "这次用英文，今后用中文回答",
        "以后用中文回答。请修复默认英文界面。导出表格。",
    ],
)
def test_temporary_override_and_product_are_separate_from_explicit_style(text):
    prefs = Preferences()
    prefs.observe(text, "event")
    assert prefs.values() == ["中文"]


@pytest.mark.parametrize("prefix", ["本项目，", "只在这个项目中，", "本仓库里"])
def test_prefixed_local_reset_keeps_user_default(tmp_path, prefix):
    store = LocalLearning(tmp_path, tmp_path / "app")
    store.complete("a", "以后用表格汇报", {}, [], True)
    store.complete("b", "本项目以后用分点汇报", {}, [], True)
    reset = prefix + "请忘记格式偏好。修复英文按钮。"
    assert "表格" in store.hint(reset, {})
    store.complete("c", reset, {}, [], False)
    assert "表格" in store.hint("继续", {}) and "分点" not in store.hint("继续", {})
    assert "表格" in LocalLearning(tmp_path, tmp_path / "other").hint("继续", {})


def test_weak_or_contradictory_persistence_signal_is_not_a_work_order():
    prefs = Preferences()
    prefs.observe("本项目以后用分点回答，修复英文按钮，页面要显示中文", "event")
    assert prefs.values() == ["分点"]
    prefs.observe("这次也请始终用表格汇报", "event-2")
    assert prefs.values() == ["分点"]


@pytest.mark.parametrize(
    "text",
    [
        "实现双语切换，默认中文，表格显示。",
        "请开发报表功能，默认表格，支持英文。",
        "Fix the export, always include sources.",
    ],
)
def test_defaults_of_a_feature_do_not_become_preferences(text):
    prefs = Preferences()
    prefs.observe(text, "1")
    assert not prefs.values()
