"""只保存学习调度信息，原评价与证据仍由评测系统管理。"""

from datetime import datetime, timezone
from typing import Literal, get_args
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


JobStatus = Literal[
    "pending", "running", "completed", "skipped", "failed", "superseded",
]
JOB_STATUSES = set(get_args(JobStatus))


class LearningJob(BaseModel):
    job_id: str = Field(default_factory=lambda: "learn-" + uuid4().hex[:16])
    batch_id: str
    run_id: str
    assessment_revision: int = Field(ge=0)
    source_family: str
    status: JobStatus
    reason: str = ""
    result_ref: str | None = None
    created_at: str = Field(default_factory=utc_now)
    updated_at: str = Field(default_factory=utc_now)
    started_at: str | None = None
    ended_at: str | None = None


class ProposalModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class SourceQuote(ProposalModel):
    source_id: str = Field(min_length=1)
    quote: str = Field(min_length=1)


class FindingProposal(ProposalModel):
    layer: Literal[
        "agent", "skill", "tool", "evaluation", "environment", "undetermined",
    ]
    observation: str = Field(min_length=1)
    interpretation: str = Field(min_length=1)
    sources: list[SourceQuote] = Field(min_length=1, max_length=6)


class LessonProposal(ProposalModel):
    kind: Literal["fact", "strategy"]
    layer: Literal[
        "agent", "skill", "tool", "evaluation", "environment", "undetermined",
    ]
    observation: str = Field(min_length=1)
    applicability: str = Field(min_length=1)
    recommended_action: str = Field(min_length=1)
    exceptions: str = Field(min_length=1)
    sources: list[SourceQuote] = Field(min_length=1, max_length=6)


class ReflectionProposal(ProposalModel):
    findings: list[FindingProposal] = Field(max_length=8)
    lessons: list[LessonProposal] = Field(max_length=8)
    no_lesson_reason: str

    @model_validator(mode="after")
    def explain_empty_result(self):
        if not self.lessons and not self.no_lesson_reason:
            raise ValueError("没有经验候选时必须说明原因")
        return self


class FindingSelection(FindingProposal):
    """新版只选择来源，由程序回填原文；旧类型继续用于历史报告。"""

    sources: list[str] = Field(min_length=1, max_length=6)


class LessonSelection(LessonProposal):
    sources: list[str] = Field(min_length=1, max_length=6)


class ReflectionSelection(ReflectionProposal):
    findings: list[FindingSelection] = Field(max_length=8)
    lessons: list[LessonSelection] = Field(max_length=8)
