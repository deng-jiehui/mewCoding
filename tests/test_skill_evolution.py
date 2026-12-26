"""技能策略需要可复验的例子、迭代历史和可回到的上一版本。"""

import json

from mewcode.evolution.adaptation import LearningTurn, LocalLearning, Recipe
from mewcode.tools import ToolResult
from mewcode.turn import TurnState, VerificationOut


def test_later_verified_workflow_can_supersede_and_revert_to_previous_version():
    r = Recipe()
    first = ["find_files", "read_file"]
    other = ["search_code", "read_file", "edit_file"]
    for task in ("a", "b", "c"):
        r.observe(task, first, True)
    for task in ("d", "e", "e", "b"):
        r.observe(task, other, True)
    assert r.steps == first and r.version == 1
    r.observe("f", other, True)
    assert r.steps == other and r.version == 2 and "edit_file" in r.hint()
    r.observe("g", other, False)
    assert r.steps == first and r.stage == "active" and "edit_file" not in r.hint()
    for task in ("h", "i", "j"):
        r.observe(task, other, True)
    assert r.steps == first


async def test_recovered_failures_produce_specific_conditional_guidance_only_after_checks(
    tmp_path,
):
    store = LocalLearning(tmp_path, tmp_path)
    for i in range(3):
        learning = LearningTurn(store, f"修复功能 {i}")
        await learning.refresh()
        assert "唯一上下文" not in learning.feedback
        learning.record("search_code", ToolResult("无匹配（pattern='用户私有词'）"))
        learning.record("search_code", ToolResult("匹配到源代码"))
        learning.record(
            "edit_file",
            ToolResult("未找到原文：old_string 在敏感路径中不存在。", is_error=True),
        )
        learning.record("read_file", ToolResult("私有文件"))
        learning.record("edit_file", ToolResult("ok"))
        turn = TurnState(verification=[VerificationOut("pytest", "passed", 0)])
        await learning.finish(turn, "completed")
    hint = store.hint("修复另一个问题", {"workflow-fix": "1"})
    assert "唯一上下文" in hint and "缩短关键词" in hint
    shown = json.loads(store.control("show"))["技能"]["workflow-fix@1"]
    assert len(shown["恢复经验"]) == 2 and shown["版本"] == 1
    raw = store.file.read_bytes().decode("utf8", errors="ignore")
    for value in ("用户私有词", "敏感路径", "私有文件", "修复功能"):
        assert value not in raw


def test_natural_rating_applies_once_and_only_to_previous_sample(tmp_path):
    store = LocalLearning(tmp_path, tmp_path)
    skills = {"audit": "v1"}
    for i in range(3):
        store.complete(
            str(i), f"帮我评审模块 {i}", skills, ["find_files", "read_file"], None
        )
        for repeat in range(2):
            store.complete(str(repeat), "这次的做法很好，以后沿用", skills, [], None)
    assert "find_files" in store.hint("评审", skills)
    store.complete("n", "上次的做法不对，不要沿用", {}, [], None)
    assert not store.hint("评审", skills)


def test_unrelated_or_quoted_praise_never_counts_as_skill_evidence(tmp_path):
    store = LocalLearning(tmp_path, tmp_path)
    skills = {"audit": "v1"}
    for i in range(3):
        store.complete(
            str(i), f"评审模块 {i}", skills, ["find_files", "read_file"], None
        )
        store.complete("feedback", "翻译：这次的做法很好，以后沿用", skills, [], None)
    assert not store.hint("评审", skills)


def test_feedback_cannot_learn_from_another_session_or_interrupted_task(tmp_path):
    store = LocalLearning(tmp_path, tmp_path)
    for i in range(3):
        store.complete(
            str(i), f"排查 {i}", {"audit": "v1"}, ["read_file", "edit_file"], None
        )
        store.complete(
            "x", "这次的做法很好，以后沿用", {}, [], None, previous="different"
        )
    assert not json.loads(store.control("show"))["技能"]


async def test_final_verified_repair_is_eligible_but_different_commands_cannot_cover_failure(
    tmp_path,
):
    store = LocalLearning(tmp_path, tmp_path)
    for i in range(3):
        learning = LearningTurn(store, f"修复跨模块问题 {i}")
        await learning.refresh()
        learning.record("read_file", ToolResult("ok"))
        learning.record("edit_file", ToolResult("ok"))
        turn = TurnState(
            verification=[
                VerificationOut("check", "failed", 1, "private stderr", "workspace"),
                VerificationOut("lint", "passed", 0, "", "workspace"),
                VerificationOut("check", "passed", 0, "", "workspace"),
            ]
        )
        await learning.finish(turn, "completed")
    guidance = store.hint("修复问题", {"workflow-fix": "1"})
    assert "相同工作区" in guidance and "原验证命令" in guidance
    assert "private stderr" not in store.file.read_bytes().decode(
        "utf-8", errors="ignore"
    )

    other = LocalLearning(tmp_path / "other", tmp_path)
    for i in range(3):
        learning = LearningTurn(other, f"修复跨模块问题 {i}")
        await learning.refresh()
        learning.record("read_file", ToolResult("ok"))
        learning.record("edit_file", ToolResult("ok"))
        turn = TurnState(
            verification=[
                VerificationOut("check", "failed", 1, "failure", "workspace"),
                VerificationOut("lint", "passed", 0, "", "workspace"),
                VerificationOut("check", "passed", 0, "", "other"),
            ]
        )
        await learning.finish(turn, "completed")
    assert not other.hint("修复问题", {"workflow-fix": "1"})


def test_unrelated_edit_or_read_cannot_teach_an_edit_recovery(tmp_path):
    learning = LearningTurn(LocalLearning(tmp_path, tmp_path), "修复回归")
    error = ToolResult("未找到原文：old_string", is_error=True)
    learning.record("edit_file", error, target="src/private-feature.py")
    learning.record("read_file", ToolResult("ok"), target="src/other.py")
    learning.record("edit_file", ToolResult("ok"), target="src/private-feature.py")
    assert not learning.trace.recovered
    learning.record("edit_file", error, target="src/private-feature.py")
    learning.record("read_file", ToolResult("ok"), target="src/private-feature.py")
    learning.record("edit_file", ToolResult("ok"), target="src/other.py")
    assert not learning.trace.recovered
    learning.record("edit_file", ToolResult("ok"), target="./src/private-feature.py")
    assert learning.trace.recovered == {"edit_context"}
    assert "private-feature" not in repr(vars(learning.trace))
