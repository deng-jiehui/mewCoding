"""失败步骤必须在原验收约束下复查，人工拒绝没有自动恢复通道。"""

import json

import pytest

from mewcode.evolution.adaptation import LearningTurn, LocalLearning
from mewcode.tools import ToolResult
from mewcode.turn import TurnState, VerificationOut

SKILL = {"workflow-fix": "1"}


def details(home):
    report = json.loads(LocalLearning(home, home).control("show"))
    return report["技能"]["workflow-fix@1"]


async def run(
    home, task, *, success=True, command="project-check", workspace="red", skip=False
):
    person = LocalLearning(home, home)
    learning = LearningTurn(person, "修复订单问题 " + str(task))
    await learning.refresh()
    for name in ("read_file", "edit_file"):
        learning.record(name, ToolResult("ok"))
    status = "skipped" if skip else "passed" if success else "failed"
    turn = TurnState(
        verification=[
            VerificationOut(
                command,
                status,
                None if skip else 0 if success else 1,
                "unpublished",
                workspace,
            )
        ]
    )
    await learning.finish(turn, "completed" if success else "verification_failed")
    assert not learning.error
    return learning.feedback


async def automatic_failure(home):
    for i in range(3):
        await run(home, i)
    assert "技能经验 v1" in await run(home, 3, success=False)
    assert details(home)["阶段"] == "rolled_back"


async def test_restore_requires_reproduced_failure_and_three_fresh_verified_successes(
    tmp_path,
):
    await automatic_failure(tmp_path)
    assert not await run(tmp_path, 0)
    assert not await run(tmp_path, 4)
    assert not await run(tmp_path, 4)
    assert not await run(tmp_path, 5)
    assert not await run(tmp_path, 6, command="simpler")
    assert not await run(tmp_path, 3, workspace="blue")
    assert not await run(tmp_path, 3, skip=True)
    state = details(tmp_path)["待复核"]
    assert state == {"原失败任务已通过": False, "新任务通过数": 2, "所需新任务": 3}
    assert not await run(tmp_path, 3)
    assert details(tmp_path)["阶段"] == "rolled_back"
    assert not await run(tmp_path, 6)
    assert "技能经验 v2" in await run(tmp_path, 7)
    assert details(tmp_path)["版本"] == 2
    assert not details(tmp_path).get("待复核")
    raw = LocalLearning(tmp_path, tmp_path).file.read_bytes()
    for token in ("订单问题", "project-check", "unpublished", "simpler"):
        assert token.encode() not in raw


async def test_new_successes_cannot_replace_the_failed_example(tmp_path):
    await automatic_failure(tmp_path)
    for task in range(10, 18):
        assert not await run(tmp_path, task)
    assert details(tmp_path)["待复核"]["新任务通过数"] == 3
    assert not await run(tmp_path, 3)
    assert "技能经验 v2" in await run(tmp_path, 20)


@pytest.mark.parametrize(
    "signal", ["bad", "rollback workflow-fix", "text", "next_failure"]
)
async def test_veto_or_second_failure_cancels_automatic_reconsideration(
    tmp_path, signal
):
    await automatic_failure(tmp_path)
    store = LocalLearning(tmp_path, tmp_path)
    if signal == "text":
        store.complete("no", "这次的做法不对，以后不要沿用", {}, [], None)
    elif signal == "next_failure":
        await run(tmp_path, 9, success=False)
    else:
        store.control(signal)
    assert not details(tmp_path).get("待复核")
    for i in (3, 4, 5, 6, 7):
        assert not await run(tmp_path, i)
    assert not store.hint("修复订单", SKILL)


async def test_user_disagreement_after_green_checks_stays_quarantined(tmp_path):
    for i in (0, 1, 2):
        await run(tmp_path, i)
    store = LocalLearning(tmp_path, tmp_path)
    store.control("bad")
    for task in (2, 3, 4, 5):
        assert not await run(tmp_path, task)
    assert not details(tmp_path).get("待复核")
    assert not store.hint("修复", SKILL)


async def test_approval_without_matching_check_does_not_count(tmp_path):
    await automatic_failure(tmp_path)
    store = LocalLearning(tmp_path, tmp_path)
    for task in (3, 4, 5, 6):
        store.complete(
            str(task), f"修复订单问题 {task}", SKILL, ["read_file", "edit_file"], None
        )
        store.control("good")
    assert not store.hint("修复", SKILL)
    assert details(tmp_path)["待复核"]["新任务通过数"] == 0


async def test_replacement_does_not_get_overwritten_by_an_old_recheck(tmp_path):
    await automatic_failure(tmp_path)
    store = LocalLearning(tmp_path, tmp_path)
    replacement = ["search_code", "read_file", "write_file"]
    for i in range(3):
        store.complete(f"other{i}", f"修复新模块 {i}", SKILL, replacement, True)
    assert details(tmp_path)["步骤"] == replacement
    assert "待复核" not in details(tmp_path)
    for task in (3, 10, 11, 12):
        await run(tmp_path, task)
    assert details(tmp_path)["步骤"] == replacement


async def test_manual_reset_erases_the_pending_recheck_and_all_support(tmp_path):
    await automatic_failure(tmp_path)
    await run(tmp_path, 4)
    store = LocalLearning(tmp_path, tmp_path)
    store.control("forget")
    assert json.loads(store.control("show"))["技能"] == {}
    assert not await run(tmp_path, 5)
    assert details(tmp_path)["样本数"] == 1
    assert "待复核" not in details(tmp_path)
