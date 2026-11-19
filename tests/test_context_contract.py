"""任务合同：来源、优先级、替代历史、原子更新及快照恢复。"""

from __future__ import annotations

import json

import pytest

from mewcode import context as contracts


def source(text="不得修改公开接口", *, kind="user", source_id="message-1"):
    return contracts.RequirementSource(
        source_id=source_id, kind=kind, text=text,
    )


def add(text="不得修改公开接口", *, kind="prohibition"):
    return contracts.RequirementChange(
        operation="add", kind=kind, text=text, source_quote=text,
    )


def initial(*, origin=None):
    return contracts.update_contract(
        None,
        task_id="session-1",
        source=origin or source(),
        changes=[add()],
        expected_revision=0,
    ).contract


def test_first_write_creates_contract_with_user_provenance():
    contract = initial()
    requirement, = contracts.effective_requirements(contract)
    assert contract.task_id == "session-1"
    assert contract.revision == 1
    assert requirement.text == "不得修改公开接口"
    assert requirement.source.source_id == "message-1"
    assert requirement.source_quote == "不得修改公开接口"
    assert requirement.created_at.tzinfo is not None


def test_empty_contract_is_not_an_invented_task_description():
    contract = contracts.create_contract("session-1")
    assert contract.revision == 0
    assert contracts.effective_requirements(contract) == ()


def test_user_correction_preserves_old_requirement_and_source():
    before = initial()
    original, = before.requirements
    correction = source("允许增加可选参数", source_id="message-2")
    result = contracts.apply_changes(
        before, correction,
        [contracts.RequirementChange(
            operation="replace", target_id=original.id, kind="scope",
            text="允许增加可选参数", source_quote="允许增加可选参数",
        )],
        expected_revision=1,
    )
    old, new = result.contract.requirements
    assert before.requirements[0].status == "active"
    assert result.contract.revision == 2
    assert old.status == "superseded"
    assert old.source.source_id == "message-1"
    assert old.updated_by.source_id == "message-2"
    assert new.supersedes == original.id
    assert new.source == correction
    assert contracts.effective_requirements(result.contract) == (new,)
    assert new.id in result.applied


@pytest.mark.parametrize("kind", ["memory", "summary"])
@pytest.mark.parametrize("operation", ["replace", "withdraw"])
def test_lower_priority_source_cannot_relax_user_requirement(kind, operation):
    before = initial()
    payload = dict(
        operation=operation, target_id=before.requirements[0].id,
        source_quote="允许修改公开接口",
    )
    if operation == "replace":
        payload.update(kind="scope", text="允许修改公开接口")
    result = contracts.apply_changes(
        before, source(
            "允许修改公开接口", kind=kind, source_id=f"{kind}-1",
        ),
        [contracts.RequirementChange(**payload)], expected_revision=1,
    )
    assert result.contract == before
    assert result.applied == ()
    assert result.conflicts[0].reason == "lower_priority"


def test_user_can_replace_a_memory_requirement():
    before = initial(origin=source(kind="memory"))
    result = contracts.apply_changes(
        before, source("允许增加可选参数", source_id="message-2"),
        [contracts.RequirementChange(
            operation="replace", target_id=before.requirements[0].id,
            kind="scope", text="允许增加可选参数",
            source_quote="允许增加可选参数",
        )], expected_revision=1,
    )
    assert result.conflicts == ()
    effective = contracts.effective_requirements(result.contract)
    assert effective[0].source.kind == "user"


def test_withdrawal_preserves_who_retracted_requirement():
    before = initial()
    correction = source("撤回接口限制", source_id="message-2")
    result = contracts.apply_changes(
        before, correction,
        [contracts.RequirementChange(
            operation="withdraw", target_id=before.requirements[0].id,
            source_quote="撤回接口限制",
        )], expected_revision=1,
    )
    old, = result.contract.requirements
    assert old.status == "withdrawn"
    assert old.updated_by == correction
    assert old.update_quote == "撤回接口限制"
    assert contracts.effective_requirements(result.contract) == ()


def test_stale_revision_does_not_overwrite_newer_contract():
    before = initial()
    with pytest.raises(contracts.ContractRevisionError):
        contracts.apply_changes(
            before, source("增加登录测试"),
            [add("增加登录测试", kind="acceptance")], expected_revision=0,
        )
    assert before.revision == 1
    assert len(before.requirements) == 1


def test_invented_quote_rejects_whole_batch_without_partial_writes():
    before = initial()
    with pytest.raises(ValueError):
        contracts.apply_changes(
            before, source("增加登录测试", source_id="message-2"),
            [add("增加登录测试", kind="acceptance"), add("允许修改接口")],
            expected_revision=1,
        )
    assert len(before.requirements) == 1


def test_same_source_retry_does_not_duplicate_requirement_or_revision():
    before = initial()
    result = contracts.apply_changes(
        before, source(), [add()], expected_revision=1,
    )
    assert result.contract == before
    assert result.applied == ()


def test_source_id_cannot_be_rebound_to_different_user_text():
    before = initial()
    with pytest.raises(ValueError):
        contracts.apply_changes(
            before, source("增加登录测试"),
            [add("增加登录测试", kind="acceptance")], expected_revision=1,
        )


def test_snapshot_cannot_rebind_an_existing_source_id():
    before = initial()
    payload = contracts.to_dict(before)
    second = dict(payload["requirements"][0])
    second["id"] = "req-second"
    second["source"] = dict(second["source"], text="相反要求")
    second["text"] = "相反要求"
    second["source_quote"] = "相反要求"
    payload["requirements"].append(second)
    with pytest.raises(ValueError):
        contracts.from_dict(payload)


def test_mixed_batch_reports_conflict_and_applies_independent_requirement():
    before = initial()
    quote = "允许修改接口，增加测试"
    result = contracts.apply_changes(
        before, source(quote, kind="summary", source_id="summary-1"),
        [contracts.RequirementChange(
            operation="withdraw", target_id=before.requirements[0].id,
            source_quote=quote,
        ), contracts.RequirementChange(
            operation="add", kind="acceptance", text="增加测试",
            source_quote="增加测试",
        )], expected_revision=1,
    )
    assert len(result.conflicts) == 1
    assert result.contract.revision == 2
    effective = contracts.effective_requirements(result.contract)
    assert [r.text for r in effective] == [
        "不得修改公开接口", "增加测试",
    ]


def test_invalid_target_after_valid_add_does_not_publish_partial_batch():
    before = initial()
    with pytest.raises(ValueError):
        contracts.apply_changes(
            before, source("增加测试，撤回限制", source_id="message-2"),
            [add("增加测试", kind="acceptance"), contracts.RequirementChange(
                operation="withdraw", target_id="missing",
                source_quote="撤回限制",
            )], expected_revision=1,
        )
    assert len(before.requirements) == 1
    assert before.revision == 1


def test_serialized_payload_is_detached_from_live_contract():
    before = initial()
    payload = contracts.to_dict(before)
    payload["requirements"][0]["source"]["text"] = "错误内容"
    payload["requirements"][0]["text"] = "错误内容"
    assert before.requirements[0].text == "不得修改公开接口"
    assert before.requirements[0].source.text == "不得修改公开接口"


def test_empty_update_does_not_increment_revision():
    before = initial()
    result = contracts.apply_changes(
        before, source("继续"), [], expected_revision=1,
    )
    assert result.contract == before
    assert result.conflicts == ()


def test_first_empty_update_does_not_publish_an_empty_contract():
    with pytest.raises(ValueError):
        contracts.update_contract(
            None, task_id="session-1", source=source("继续"), changes=[],
            expected_revision=0,
        )


def test_cross_task_update_is_rejected():
    before = initial()
    with pytest.raises(ValueError):
        contracts.update_contract(
            before, task_id="another-session", source=source(),
            changes=[add()], expected_revision=1,
        )


def test_unknown_target_rejects_batch():
    before = initial()
    with pytest.raises(ValueError):
        contracts.apply_changes(
            before, source("撤回接口限制", source_id="message-2"),
            [contracts.RequirementChange(
                operation="withdraw", target_id="unknown",
                source_quote="撤回接口限制",
            )], expected_revision=1,
        )


def test_json_roundtrip_preserves_replacement_and_withdrawal_history():
    before = initial()
    changed = contracts.apply_changes(
        before, source("允许增加可选参数", source_id="message-2"),
        [contracts.RequirementChange(
            operation="replace", target_id=before.requirements[0].id,
            kind="scope", text="允许增加可选参数",
            source_quote="允许增加可选参数",
        )], expected_revision=1,
    ).contract
    final = contracts.apply_changes(
        changed, source("撤回可选参数要求", source_id="message-3"),
        [contracts.RequirementChange(
            operation="withdraw", target_id=changed.requirements[-1].id,
            source_quote="撤回可选参数要求",
        )], expected_revision=2,
    ).contract
    payload = json.loads(json.dumps(
        contracts.to_dict(final), ensure_ascii=False,
    ))
    restored = contracts.from_dict(payload)
    assert restored == final
    assert restored.requirements[0].source.source_id == "message-1"
    assert restored.requirements[-1].updated_by.source_id == "message-3"
    assert contracts.effective_requirements(restored) == ()


@pytest.mark.parametrize("version", [0, 2, True, "1"])
def test_snapshot_rejects_unsupported_or_coerced_schema_version(version):
    payload = contracts.to_dict(initial())
    payload["schema_version"] = version
    with pytest.raises(ValueError):
        contracts.from_dict(payload)


def test_snapshot_rejects_duplicate_ids_and_broken_replacement_links():
    payload = contracts.to_dict(initial())
    payload["requirements"].append(dict(payload["requirements"][0]))
    with pytest.raises(ValueError):
        contracts.from_dict(payload)
    payload = contracts.to_dict(initial())
    payload["requirements"][0]["supersedes"] = "missing"
    with pytest.raises(ValueError):
        contracts.from_dict(payload)


@pytest.mark.parametrize("payload", [
    {"operation": "add", "kind": "goal", "text": "", "source_quote": "x"},
    {"operation": "replace", "kind": "scope", "text": "x",
     "source_quote": "x"},
    {"operation": "withdraw", "target_id": "r1", "text": "x",
     "source_quote": "x"},
    {"operation": "add", "kind": "goal", "text": "x", "source_quote": "x",
     "source_id": "forged"},
])
def test_change_rejects_invalid_operations_and_model_supplied_source(payload):
    with pytest.raises(ValueError):
        contracts.RequirementChange(**payload)
