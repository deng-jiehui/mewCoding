"""工作状态：版本校验、证据绑定、原子保存和过期降级。"""

import json
import os
import subprocess

import pytest

from mewcode import context as api
from mewcode.context.state import evolve_state
from mewcode.providers.base import ToolCallDone
from mewcode.tools.base import ToolResult


@pytest.fixture
def repo(tmp_path):
    subprocess.run(
        ["git", "init", "-q", str(tmp_path)], check=True,
        capture_output=True,
    )
    path = tmp_path / "code.py"
    path.write_text("value = 1\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(tmp_path), "add", "code.py"], check=True,
        capture_output=True,
    )
    return tmp_path


def record(repo, *, task="task", agent="main", result=None):
    store = api.EvidenceStore(repo, task, agent)
    snapshot = api.capture_repository(repo)
    ref = store.record_tool_result(
        ToolCallDone("c1", "run_command", {"command": "pytest -q"}),
        result or ToolResult("1 passed", exit_code=0),
        before=snapshot, after=snapshot,
    )
    return store, ref


def with_evidence(ref):
    state = api.create_state(ref.task_id, ref.agent_id)
    return api.WorkingState.model_validate({
        **state.model_dump(), "evidence": (ref,),
    })


def update(state, **kwargs):
    return api.apply_state_changes(
        state, api.StateChanges(**kwargs), expected_revision=state.revision,
    )


def test_updates_preserve_old_snapshot_and_reject_stale_revision():
    old = api.create_state("task", "main")
    new = update(
        old, phase="修复", next_action="运行回归",
        items=[api.WorkItem(id="fix", text="修复登录", status="doing")],
    )
    assert old.phase is None and old.items == ()
    assert new.revision == 1 and new.next_action == "运行回归"
    with pytest.raises(api.StateRevisionError):
        api.apply_state_changes(
            new, api.StateChanges(phase="验证"), expected_revision=0,
        )
    assert update(new).revision == new.revision


def test_verified_requires_evidence_and_rejects_runtime_fields():
    with pytest.raises(ValueError):
        api.WorkItem(id="x", text="已完成", status="verified")
    with pytest.raises(ValueError):
        api.StateChanges(task_id="other")
    with pytest.raises(ValueError):
        api.StateChanges(lifecycle="waiting")


def test_successful_evidence_can_verify_item(repo):
    store, ref = record(repo)
    state = with_evidence(ref)
    new = api.apply_state_changes(
        state,
        api.StateChanges(items=[api.WorkItem(
            id="test", text="运行指定测试", status="verified",
            evidence_ids=(ref.id,),
        )]),
        expected_revision=0, evidence_store=store, cwd=repo,
    )
    assert new.items[0].status == "verified"
    assert store.read_evidence(ref.id).content == "1 passed"


@pytest.mark.parametrize("failure", ["nonzero", "tool_error", "unknown"])
def test_failed_or_unknown_command_cannot_verify(repo, failure):
    result = {
        "nonzero": ToolResult("exit code: 1", exit_code=1),
        "tool_error": ToolResult("权限拒绝", is_error=True),
        "unknown": ToolResult("exit code: 0"),
    }[failure]
    store, ref = record(repo, result=result)
    with pytest.raises(ValueError):
        api.apply_state_changes(
            with_evidence(ref),
            api.StateChanges(items=[api.WorkItem(
                id="test", text="测试", status="verified",
                evidence_ids=(ref.id,),
            )]),
            expected_revision=0, evidence_store=store, cwd=repo,
        )


@pytest.mark.parametrize("outcome", ["failed", "unknown", "cancelled"])
@pytest.mark.parametrize("change", ["none", "changed", "missing", "corrupt"])
def test_refresh_checks_applicability_not_historical_outcome(
    repo, outcome, change,
):
    store = api.EvidenceStore(repo, "task", "main")
    snapshot = api.capture_repository(repo)
    result = (
        ToolResult("命令报错", is_error=True, exit_code=1)
        if outcome == "failed" else ToolResult("执行结果未确认")
    )
    ref = store.record_tool_result(
        ToolCallDone("inspect", "run_command", {"command": "inspect"}),
        result, before=snapshot, after=snapshot,
        cancelled=outcome == "cancelled",
    )
    # 历史事项的语义判定已存档，此处仅检查证据当前是否适用。
    state = evolve_state(with_evidence(ref), items=(api.WorkItem(
        id="inspect", text="已记录命令异常", status="verified",
        evidence_ids=(ref.id,),
    ),))
    if change == "changed":
        (repo / "code.py").write_text("changed", encoding="utf-8")
    elif change == "missing":
        (store.directory / f"{ref.id}.json").unlink()
    elif change == "corrupt":
        (store.directory / f"{ref.id}.json").write_text(
            "{}", encoding="utf-8",
        )

    refreshed = api.refresh_evidence(state, store, repo)

    expected = "verified" if change == "none" else "needs_verification"
    assert refreshed.items[0].status == expected
    assert refreshed.items[0].evidence_ids == (ref.id,)
    assert refreshed.evidence[0].outcome == outcome
    if change == "none":
        assert refreshed == state
        assert store.read_evidence(ref.id).content == result.content


@pytest.mark.parametrize("change", ["tracked", "untracked", "branch"])
def test_repository_changes_expire_evidence(repo, change):
    store, ref = record(repo)
    assert store.check_evidence(ref, repo) == "valid"
    if change == "tracked":
        (repo / "code.py").write_text("value = 2\n", encoding="utf-8")
    elif change == "untracked":
        path = repo / "new.py"
        path.write_text("first", encoding="utf-8")
        _, ref = record(repo)
        path.write_text("later", encoding="utf-8")
    else:
        subprocess.run(
            ["git", "-C", str(repo), "symbolic-ref", "HEAD",
             "refs/heads/other"], check=True, capture_output=True,
        )
    assert store.check_evidence(ref, repo) == "stale"


def test_changed_during_command_cannot_verify(repo):
    store = api.EvidenceStore(repo, "task", "main")
    before = api.capture_repository(repo)
    (repo / "code.py").write_text("changed", encoding="utf-8")
    ref = store.record_tool_result(
        ToolCallDone("x", "run_command", {"command": "test"}),
        ToolResult("passed", exit_code=0), before=before,
        after=api.capture_repository(repo),
    )
    assert store.check_evidence(ref, repo) == "stale"


def test_evidence_isolation_and_tampering_rejected(repo):
    store, ref = record(repo)
    other = api.EvidenceStore(repo, "other", "main")
    with pytest.raises((ValueError, OSError)):
        other.read_evidence(ref.id)
    with pytest.raises(ValueError):
        store.read_evidence("../../outside")
    evidence_file, = list(store.directory.glob("*.json"))
    data = json.loads(evidence_file.read_text(encoding="utf-8"))
    data["content"] = "伪造通过"
    evidence_file.write_text(json.dumps(data), encoding="utf-8")
    assert store.check_evidence(ref, repo) == "unavailable"


def test_non_git_file_evidence_tracks_file_hash(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("before", encoding="utf-8")
    store = api.EvidenceStore(tmp_path, "task", "main")
    snap = api.capture_repository(tmp_path, paths=[path])
    ref = store.record_tool_result(
        ToolCallDone("read", "read_file", {"path": "a.txt"}),
        ToolResult("before"), before=snap, after=snap,
    )
    assert store.check_evidence(ref, tmp_path) == "valid"
    path.write_text("after", encoding="utf-8")
    assert store.check_evidence(ref, tmp_path) == "stale"


def test_attach_and_restore_demotes_stale_verified_item(repo):
    evidence, ref = record(repo)
    state = update(
        with_evidence(ref),
        items=[api.WorkItem(id="t", text="测试", status="doing")],
    )
    state = api.attach_evidence(
        state, "t", [ref.id], expected_revision=state.revision,
    )
    assert state.items[0].evidence_ids == (ref.id,)
    state = api.apply_state_changes(
        state, api.StateChanges(items=[api.WorkItem(
            **{**state.items[0].model_dump(), "status": "verified"},
        )]), expected_revision=state.revision,
        evidence_store=evidence, cwd=repo,
    )
    store = api.StateStore(repo, "task", "main")
    store.save_state(state)
    assert store.load_state().items[0].status == "verified"
    (repo / "code.py").write_text("later", encoding="utf-8")
    restored = store.load_state()
    assert restored.items[0].status == "needs_verification"
    assert restored.items[0].evidence_ids == (ref.id,)


def test_atomic_save_failure_keeps_previous_snapshot(repo, monkeypatch):
    store = api.StateStore(repo, "task", "main")
    state = api.create_state("task", "main")
    store.save_state(state)

    def fail(*args):
        raise OSError("磁盘写入失败")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        store.save_state(update(state, phase="修改"))
    assert store.load_state().revision == 0


def test_corrupt_state_and_foreign_evidence_are_rejected(repo):
    _, ref = record(repo, task="foreign")
    state = api.create_state("task", "main")
    with pytest.raises(ValueError):
        api.WorkingState.model_validate({
            **state.model_dump(), "evidence": (ref,),
        })
    store = api.StateStore(repo, "task", "main")
    store.save_state(state)
    data = json.loads(store.path.read_text(encoding="utf-8"))
    data["schema_version"] = 999
    store.path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        store.load_state()


def test_invalid_batch_does_not_publish_partial_changes():
    state = api.create_state("task", "main")
    with pytest.raises(ValueError):
        update(state, phase="不能应用", items=[api.WorkItem(
            id="x", text="错误引用", evidence_ids=("ev-" + "a" * 32,),
        )])
    assert state.revision == 0 and state.phase is None


def test_snapshot_roundtrip_and_version_type_validation():
    state = update(api.create_state("task", "main"), phase="修复")
    assert api.state_from_dict(api.state_to_dict(state)) == state
    with pytest.raises(api.StateRevisionError):
        api.apply_state_changes(
            state, api.StateChanges(phase="验证"), expected_revision=True,
        )


def test_missing_evidence_demotes_verified_item(repo):
    evidence, ref = record(repo)
    state = api.apply_state_changes(
        with_evidence(ref), api.StateChanges(items=[api.WorkItem(
            id="x", text="测试", status="verified", evidence_ids=(ref.id,),
        )]), expected_revision=0, evidence_store=evidence, cwd=repo,
    )
    evidence_file, = list(evidence.directory.glob("*.json"))
    evidence_file.unlink()
    new = api.refresh_evidence(state, evidence, repo)
    assert new.items[0].status == "needs_verification"
    assert state.items[0].status == "verified"


def test_conflicting_evidence_outcome_is_rejected(repo):
    store, ref = record(repo, result=ToolResult("failed", exit_code=3))
    data = store.read_evidence(ref.id).model_dump(mode="json")
    data["ref"]["outcome"] = "succeeded"
    with pytest.raises(ValueError):
        api.EvidenceRecord.model_validate(data)


def test_head_commit_changes_expire_evidence(repo):
    store, ref = record(repo)
    subprocess.run([
        "git", "-C", str(repo), "-c", "user.name=Test",
        "-c", "user.email=test@example.invalid", "commit", "--no-verify",
        "-qm", "initial",
    ], check=True, capture_output=True)
    assert store.check_evidence(ref, repo) == "stale"
