import pytest
from pydantic import ValidationError

from mewcode.runtime.execution import ExecutionRecord, ExecutionStatus, OutcomeStatus


REQUEST = dict(operation_id="op-1", run_id="run-1", tool_name="edit_file",
               cwd="/project", request_hash="hash-1")


def test_pending_has_no_outcome():
    record = ExecutionRecord(**REQUEST)
    assert record.execution_status is ExecutionStatus.PENDING
    assert record.outcome_status is None
    assert record.attempt == 1


@pytest.mark.parametrize("status", ["timed_out", "cancelled", "failed"])
@pytest.mark.parametrize("outcome", [OutcomeStatus.SUCCESS, OutcomeStatus.FAILURE])
def test_reconcile_preserves_execution_history(status, outcome):
    record = ExecutionRecord(**REQUEST, execution_status=status, outcome_status="unknown")
    restored = ExecutionRecord.model_validate_json(record.model_dump_json())
    resolved = restored.reconcile(outcome)
    assert restored.outcome_status is OutcomeStatus.UNKNOWN
    assert resolved.outcome_status is outcome
    assert resolved.execution_status == status
    assert resolved.operation_id == record.operation_id
    with pytest.raises(ValueError):
        resolved.reconcile(outcome)


@pytest.mark.parametrize("fields", [
    {"attempt": 0},
    {"outcome_status": "unknown"},
    {"execution_status": "running", "outcome_status": "success"},
    {"execution_status": "timed_out"},
    {"execution_status": "succeeded", "outcome_status": "failure"},
])
def test_invalid_record(fields):
    with pytest.raises(ValidationError):
        ExecutionRecord(**REQUEST, **fields)


def test_retry_can_share_operation_id_without_overwriting_first_attempt():
    first = ExecutionRecord(**REQUEST, execution_status="timed_out", outcome_status="failure")
    retry = ExecutionRecord(**REQUEST, attempt=2, execution_status="succeeded", outcome_status="success")
    attempts = {(r.operation_id, r.attempt): r for r in (first, retry)}
    assert attempts[("op-1", 1)].execution_status is ExecutionStatus.TIMED_OUT
    assert attempts[("op-1", 2)].execution_status is ExecutionStatus.SUCCEEDED
