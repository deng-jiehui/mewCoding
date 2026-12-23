"""单次工具尝试的记录。执行结束原因与实际操作结果分别保存。"""

from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ExecutionStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


class OutcomeStatus(StrEnum):
    SUCCESS = "success"
    FAILURE = "failure"
    UNKNOWN = "unknown"


class ExecutionRecord(BaseModel):
    """同一逻辑操作的重试沿用 operation_id，递增 attempt。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation_id: str = Field(min_length=1)
    attempt: int = Field(default=1, ge=1)
    run_id: str = Field(min_length=1)
    tool_name: str = Field(min_length=1)
    cwd: str = Field(min_length=1)
    request_hash: str = Field(min_length=1)
    owner_pid: int | None = Field(default=None, gt=0)
    execution_status: ExecutionStatus = ExecutionStatus.PENDING
    outcome_status: OutcomeStatus | None = None

    @model_validator(mode="after")
    def validate_status(self) -> Self:
        active = self.execution_status in (ExecutionStatus.PENDING, ExecutionStatus.RUNNING)
        if active and self.outcome_status is not None:
            raise ValueError("尚未结束的尝试不能登记最终结果")
        if not active and self.outcome_status is None:
            raise ValueError("已结束的尝试必须登记结果，无法确认时使用 unknown")
        if (self.execution_status == ExecutionStatus.SUCCEEDED
                and self.outcome_status != OutcomeStatus.SUCCESS):
            raise ValueError("执行成功需要确认操作成功")
        return self

    def reconcile(self, outcome: OutcomeStatus) -> Self:
        """仅在取得明确证据后核对结果，保留原执行状态。"""
        if self.outcome_status != OutcomeStatus.UNKNOWN:
            raise ValueError("只能核对结果未知的尝试")
        if outcome == OutcomeStatus.UNKNOWN:
            raise ValueError("核对需要明确结果")
        return self.model_validate({**self.model_dump(), "outcome_status": outcome})
