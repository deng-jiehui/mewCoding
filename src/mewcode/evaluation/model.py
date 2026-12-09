"""评测公共契约：执行状态、评价与学习材料分别保存。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Assessment(BaseModel):
    revision: int = 1
    status: Literal["passed", "failed", "pending_review", "unavailable"]
    solved: bool | None = None
    raw_accepted: bool | None = None
    source: str = "legacy"
    scorer_version: str = "unknown"
    reason: str = ""
    reviewer: str | None = None
    created_at: str = Field(default_factory=utc_now)


class LearningFeedback(BaseModel):
    schema_version: str = "evaluation-feedback-v1"
    run_id: str
    assessment_revision: int
    availability: Literal["available", "withheld", "unavailable"]
    reason: str = ""
    assessment: dict = Field(default_factory=dict)
    task: dict = Field(default_factory=dict)
    execution: dict = Field(default_factory=dict)
    usage: dict = Field(default_factory=dict)
    opik: dict = Field(default_factory=dict)
    failed_checks: list[dict] = Field(default_factory=list)
    passed_checks: list[dict] = Field(default_factory=list)
    source_refs: list[dict] = Field(default_factory=list)
    attribution: dict = Field(
        default_factory=lambda: {
            "layer": "undetermined",
            "source": "not_reviewed",
        }
    )
