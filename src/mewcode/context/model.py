"""任务合同模型；来源由运行时提供，模型只能提交候选变更。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StringConstraints,
    field_validator,
    model_validator,
)


def utc_now() -> datetime:
    """生成带时区的运行时时间，不使用模型提交的时间戳。"""
    return datetime.now(timezone.utc)


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("文本不能只包含空白")
    return value


NonBlank = Annotated[
    str, StringConstraints(strict=True, min_length=1),
    AfterValidator(_nonblank),
]
SourceKind = Literal["user", "memory", "summary"]
RequirementKind = Literal["goal", "scope", "prohibition", "acceptance"]
Operation = Literal["add", "replace", "withdraw"]

# 优先级不接受外部赋值，用户要求高于记忆和自动摘要。
SOURCE_PRIORITY = {"user": 2, "memory": 1, "summary": 0}


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class RequirementSource(_FrozenModel):
    """输入入口绑定的来源；文本保留原样，供引用校验。"""

    source_id: NonBlank
    kind: SourceKind
    text: NonBlank
    created_at: AwareDatetime = Field(default_factory=utc_now)


def bind_source(
    known: dict[str, RequirementSource], source: RequirementSource,
) -> RequirementSource:
    """同一来源 ID 绑定同一身份和原文，重试时复用首次记录的时间。"""
    previous = known.get(source.source_id)
    if previous is not None:
        if previous.kind != source.kind or previous.text != source.text:
            raise ValueError("来源 ID 已绑定其他身份或原文")
        return previous
    known[source.source_id] = source
    return source


class RequirementChange(_FrozenModel):
    """模型候选变更，不包含来源身份、合同版本或时间戳。"""

    operation: Operation
    source_quote: NonBlank
    kind: RequirementKind | None = None
    text: NonBlank | None = None
    target_id: NonBlank | None = None

    @model_validator(mode="after")
    def check_operation(self) -> RequirementChange:
        if self.operation == "add" and self.target_id is not None:
            raise ValueError("新增要求不能指定替代目标")
        if self.operation != "add" and self.target_id is None:
            raise ValueError("替代或撤回必须指定目标要求")
        if self.operation == "withdraw":
            if self.kind is not None or self.text is not None:
                raise ValueError("撤回不能携带新的要求正文或类型")
        elif self.kind is None or self.text is None:
            raise ValueError("新增或替代必须提供类型和正文")
        return self


class Requirement(_FrozenModel):
    """要求及其历史状态；替代和撤回保留原来源与更新来源。"""

    id: NonBlank
    kind: RequirementKind
    text: NonBlank
    source: RequirementSource
    source_quote: NonBlank
    status: Literal["active", "superseded", "withdrawn"] = "active"
    supersedes: NonBlank | None = None
    updated_by: RequirementSource | None = None
    update_quote: NonBlank | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime

    @model_validator(mode="after")
    def check_history(self) -> Requirement:
        if self.source_quote not in self.source.text:
            raise ValueError("要求引用不在原始来源中")
        if self.updated_at < self.created_at:
            raise ValueError("要求更新时间不能早于创建时间")
        if self.status == "active":
            if self.updated_by is not None or self.update_quote is not None:
                raise ValueError("有效要求不能携带结束来源")
        else:
            if self.updated_by is None or self.update_quote is None:
                raise ValueError("结束要求必须保留更新来源及引用")
            if self.update_quote not in self.updated_by.text:
                raise ValueError("更新引用不在原始来源中")
            if (
                SOURCE_PRIORITY[self.updated_by.kind]
                < SOURCE_PRIORITY[self.source.kind]
            ):
                raise ValueError("低优先级来源不能结束高优先级要求")
        return self


class TaskContract(_FrozenModel):
    """一个任务的不可变合同快照，revision 每批有效变更递增一次。"""

    schema_version: StrictInt = 1
    task_id: NonBlank
    revision: Annotated[StrictInt, Field(ge=0)] = 0
    requirements: tuple[Requirement, ...] = ()
    created_at: AwareDatetime
    updated_at: AwareDatetime

    @field_validator("schema_version")
    @classmethod
    def check_schema_version(cls, value: int) -> int:
        if value != 1:
            raise ValueError("不支持的合同格式版本")
        return value

    @model_validator(mode="after")
    def check_links(self) -> TaskContract:
        if self.updated_at < self.created_at:
            raise ValueError("合同更新时间不能早于创建时间")
        seen: dict[str, Requirement] = {}
        replaced: set[str] = set()
        sources: dict[str, RequirementSource] = {}
        for item in self.requirements:
            if item.id in seen:
                raise ValueError("要求 ID 重复")
            if not (
                self.created_at <= item.created_at
                <= item.updated_at <= self.updated_at
            ):
                raise ValueError("要求时间不在合同生命周期内")
            for origin in (item.source, item.updated_by):
                if (
                    origin is not None
                    and bind_source(sources, origin) != origin
                ):
                    raise ValueError("同一来源 ID 的时间记录不一致")
            if item.supersedes is not None:
                previous = seen.get(item.supersedes)
                if previous is None or previous.status != "superseded":
                    raise ValueError("替代目标不存在或未标记为已替代")
                if previous.id in replaced:
                    raise ValueError("同一要求不能被重复替代")
                if (
                    previous.updated_by != item.source
                    or previous.update_quote != item.source_quote
                    or previous.updated_at != item.created_at
                ):
                    raise ValueError("替代双方的来源或时间不一致")
                replaced.add(previous.id)
            seen[item.id] = item
        if any(
            r.status == "superseded" and r.id not in replaced
            for r in self.requirements
        ):
            raise ValueError("已替代要求缺少后继记录")
        return self


class ContractConflict(_FrozenModel):
    """未应用的候选；保留内容交给调用方处理，不做语义猜测。"""

    change: RequirementChange
    reason: Literal["lower_priority"]


class ContractUpdate(_FrozenModel):
    contract: TaskContract
    applied: tuple[str, ...] = ()
    conflicts: tuple[ContractConflict, ...] = ()
