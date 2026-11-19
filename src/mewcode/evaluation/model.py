"""评测公共契约：执行状态、评价与学习材料分别保存。"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field, model_validator


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class SkillEvalCase:
    """共用题目契约；原脚本保留同名导入。"""

    case_id: str
    skill: str
    split: str
    prompt: str
    files: dict[str, str]
    allowed_changes: tuple[str, ...]
    judge: dict
    sha256: str
    suite: str = "v1"
    difficulty: str | None = None

    def commands(self) -> list[str]:
        return [
            command.replace("{python}", f'"{sys.executable}"')
            for command in self.judge.get("commands", [])
        ]

    def user_prompt(self) -> str:
        if (
            self.suite in {"v2", "iteration"}
            and self.skill == "failure-triage"
        ):
            return self.prompt + (
                '\n最后输出 JSON 代码块：{"category": '
                '"environment|product|test_assumption|unknown", '
                '"evidence_ids": ["实际完整证据ID"], "reason": "观察与根因机制"}。'
                "关键观察需引用对应工具证据；探测方式由你自行决定。"
            )
        commands = self.commands()
        if not commands:
            return self.prompt
        return (
            self.prompt + "\n本题标准化探测命令如下；可自动核验的诊断需引用"
            " CONTRACT.md 的读取证据及两次命令的真实 evidence_id。\n"
            + "\n".join(commands)
            + '\n最后输出一个 JSON 代码块：{"category": '
            '"environment|product|test_assumption|unknown", '
            '"evidence_ids": ["ev-..."], "reason": "观察与结论"}。'
        )


class Variant(BaseModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9_-]*$")
    group: Literal["baseline", "skill", "candidate"] = "baseline"
    skill_root: str | None = None


class BatchDraft(BaseModel):
    name: str = "评测实验"
    suite: Literal["v1", "v2", "iteration", "swebench-lite"] = "v1"
    case_ids: list[str] = Field(min_length=1)
    variants: list[Variant] = Field(
        default_factory=lambda: [
            Variant(name="baseline"),
            Variant(name="skill", group="skill"),
        ]
    )
    repeats: int = Field(default=1, ge=1, le=20)
    max_calls_per_run: int = Field(default=15, ge=1, le=200)
    max_total_calls: int = Field(default=60, ge=0)
    max_tokens: int = Field(default=3072, ge=128)
    mode: Literal["scripted", "real"] = "scripted"
    config_path: str | None = None
    model: str | None = None
    diagnostic_policy: Literal["frozen", "dimensions"] = "dimensions"
    learning_role: Literal["development", "held_out", "regression"] = (
        "development"
    )

    @model_validator(mode="after")
    def unique_variants(self):
        if not self.variants or len({v.name for v in self.variants}) != len(
            self.variants
        ):
            raise ValueError("版本组不能为空或重名")
        if len(set(self.case_ids)) != len(self.case_ids):
            raise ValueError("题目不能重复")
        if self.mode == "real" and not self.config_path:
            raise ValueError("真实评测必须指定配置文件")
        if self.suite == "swebench-lite" and (
            self.mode != "real"
            or any(v.group != "baseline" or v.skill_root for v in self.variants)
        ):
            raise ValueError("SWE-bench 首批仅支持真实模型的无 Skill 基线")
        return self


class EvaluationRequest(BaseModel):
    run_id: str
    batch_id: str
    suite_revision: str
    case_id: str
    repeat: int
    agent_version: str
    split: str
    budget_id: str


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
