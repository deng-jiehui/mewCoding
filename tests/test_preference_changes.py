"""同一条消息中撤回和重新指定的偏好必须按顺序生效。"""

import pytest

from mewcode.evolution.adaptation import LocalLearning
from mewcode.evolution.preferences import Preferences, retractions


@pytest.mark.parametrize("sep", ["，", "。", "\n", "；"])
def test_replace_does_not_cancel_unrelated_fields(sep):
    profile = Preferences()
    profile.observe("以后中文回答，分点汇报。", "one")
    profile.observe(f"忘记格式偏好{sep}以后用段落形式回答。", "two")
    assert profile.effective("general") == {"language": "中文", "format": "段落"}
    profile.observe(f"以后用表格回答{sep}忘记格式偏好。", "three")
    assert profile.effective("general") == {"language": "中文"}


def test_multiple_changes_keep_their_order():
    p = Preferences()
    p.observe("以后用英文，回答要简洁。", "a")
    p.observe(
        "忘记长度偏好。以后回复时用表格。请忘记语言偏好，以后用中文。忘记格式偏好。",
        "b",
    )
    assert p.effective("general") == {"language": "中文"}
    assert not p.pending


def test_explicit_change_does_not_store_surrounding_examples_or_one_off_requests():
    p = Preferences()
    p.observe("以后用英文，请分点汇报。", "a")
    p.observe("忘记格式偏好。请更简洁。修改默认英文界面。", "b")
    assert p.effective("general") == {"language": "英文"}
    assert not p.pending
    p.observe("请忘记语言偏好。仅本次用中文汇报。", "c")
    assert not p.confirmed and not p.pending


def test_project_override_and_global_reset(tmp_path):
    repo = LocalLearning(tmp_path, tmp_path / "first")
    other = LocalLearning(tmp_path, tmp_path / "other")
    repo.complete("1", "以后用中文回答，默认分点。", {}, [], None)
    repo.complete("2", "本仓库以后用段落形式。", {}, [], True)
    repo.complete("3", "本仓库，忘记格式偏好。以后本项目用表格汇报。", {}, [], False)
    assert "表格" in repo.hint("继续", {})
    assert "分点" in other.hint("继续", {})
    repo.complete(
        "4", "Please forget my format preference for this repo.", {}, [], True
    )
    assert "分点" in repo.hint("继续", {})
    repo.complete("5", "Forget my language preference.", {}, [], True)
    assert "中文" not in other.hint("继续", {})


@pytest.mark.parametrize(
    "text",
    [
        "Forget my language preference?",
        "Forget my preference manager settings.",
        "Please forget my preferences if possible.",
        'Please translate "forget my preferences".',
        "Don't forget my format preference.",
        "实现忘记偏好按钮。给出表格示例。",
        "别忘记格式偏好。仅这次用英文。",
        "请忘记语言偏好。不要记住",
    ],
)
def test_not_a_clear_reset(text):
    assert retractions(text) == []


def test_english_reset_is_scoped_to_an_explicit_topic():
    profile = Preferences()
    profile.observe("以后回复用表格。", "1")
    profile.observe("以后审查代码分点汇报，按严重程度排序。", "2")
    profile.observe(
        "Please forget my code review format preference. Always answer in English.", "3"
    )
    assert profile.effective("review") == {
        "format": "表格",
        "language": "英文",
        "review": "按严重程度排序",
    }
    profile.observe("Forget my preferences.", "4")
    assert not profile.confirmed


def test_project_scope_inside_a_compound_replacement_cannot_leak(tmp_path):
    repo = LocalLearning(tmp_path, tmp_path / "first")
    other = LocalLearning(tmp_path, tmp_path / "other")
    repo.complete("a", "默认用表格汇报。", {}, [], True)
    repo.complete("b", "本项目，忘记格式偏好，以后改用段落形式回答。", {}, [], True)
    assert "段落" in repo.hint("继续", {})
    assert "表格" in other.hint("继续", {})
    repo.complete("c", "请忘记本项目的格式偏好，以后所有项目分点回答。", {}, [], True)
    assert "分点" in other.hint("继续", {})


def test_context_survives_only_within_the_same_replacement():
    p = Preferences()
    p.observe("默认用表格，审查代码时用段落形式。", "a")
    p.observe("忘记代码审查时的格式偏好，以后改用分点汇报。", "b")
    assert p.effective("general") == {"format": "表格"}
    assert p.effective("review") == {"format": "分点"}
    p.observe("请忘记代码审查时的格式偏好。以后回复用段落形式。", "c")
    assert p.effective("general") == {"format": "段落"}


def test_vague_singular_english_request_does_not_erase_a_profile():
    assert not retractions("Forget my preference.")
    assert not retractions("Forget my style preference.")
    assert retractions("Please forget my preferences.")
