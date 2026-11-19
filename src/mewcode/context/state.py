"""工作状态不可变快照、候选更新校验和原子持久化。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime, Field, StrictInt, field_validator, model_validator,
)

from mewcode.context.evidence import (
    EvidenceId, EvidenceRef, EvidenceStore, atomic_write, storage_directory,
)
from mewcode.context.contract import from_dict as contract_from_dict
from mewcode.context.contract import to_dict as contract_to_dict
from mewcode.context.model import NonBlank, TaskContract, _FrozenModel, utc_now

ItemStatus = Literal[
    "pending", "doing", "needs_verification", "verified", "blocked",
]
Lifecycle = Literal[
    "running", "waiting", "failed", "cancelled", "budget_exhausted",
]


class WorkItem(_FrozenModel):
    id: NonBlank
    text: NonBlank
    status: ItemStatus = "pending"
    evidence_ids: tuple[EvidenceId, ...] = ()
    blocked_reason: NonBlank | None = None

    @model_validator(mode="after")
    def check_status(self) -> WorkItem:
        if self.status == "verified" and not self.evidence_ids:
            raise ValueError("已验证事项必须关联证据")
        if self.status == "blocked" and self.blocked_reason is None:
            raise ValueError("阻塞事项必须说明原因")
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("证据引用不能重复")
        return self


class StateChanges(_FrozenModel):
    """模型可以提出的候选字段；身份、证据内容和生命周期由运行时绑定。"""

    phase: NonBlank | None = None
    next_action: NonBlank | None = None
    blocked_reason: NonBlank | None = None
    items: tuple[WorkItem, ...] = ()

    @model_validator(mode="after")
    def unique_items(self) -> StateChanges:
        if len({item.id for item in self.items}) != len(self.items):
            raise ValueError("同批更新的事项 ID 不能重复")
        return self


class WorkingState(_FrozenModel):
    schema_version: StrictInt = 1
    task_id: NonBlank
    agent_id: NonBlank
    revision: Annotated[StrictInt, Field(ge=0)] = 0
    lifecycle: Lifecycle = "waiting"
    recovery_hint: NonBlank | None = None
    phase: NonBlank | None = None
    next_action: NonBlank | None = None
    blocked_reason: NonBlank | None = None
    items: tuple[WorkItem, ...] = ()
    evidence: tuple[EvidenceRef, ...] = ()
    modified_files: tuple[NonBlank, ...] = ()
    active_calls: tuple[NonBlank, ...] = ()
    stop_reason: Literal[
        "completed", "max_iterations", "cancelled", "unknown_tool", "error",
    ] | None = None
    last_error: str | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime

    @field_validator("schema_version")
    @classmethod
    def check_version(cls, value: int) -> int:
        if value != 1:
            raise ValueError("不支持的工作状态格式版本")
        return value

    @model_validator(mode="after")
    def check_links(self) -> WorkingState:
        if self.updated_at < self.created_at:
            raise ValueError("更新时间不能早于创建时间")
        if len({item.id for item in self.items}) != len(self.items):
            raise ValueError("工作事项 ID 重复")
        ids = {ref.id for ref in self.evidence}
        if len(ids) != len(self.evidence):
            raise ValueError("证据 ID 重复")
        for ref in self.evidence:
            if (ref.task_id, ref.agent_id) != (self.task_id, self.agent_id):
                raise ValueError("证据不属于当前任务或 Agent")
        for item in self.items:
            if not set(item.evidence_ids) <= ids:
                raise ValueError("事项引用了不存在的证据")
        return self


class StateRevisionError(ValueError):
    """快照版本不匹配；接线层仍须串行化读改写。"""


def create_state(task_id: str, agent_id: str) -> WorkingState:
    now = utc_now()
    return WorkingState(
        task_id=task_id, agent_id=agent_id, created_at=now, updated_at=now,
    )


def evolve_state(state: WorkingState, **fields) -> WorkingState:
    """内部运行时更新入口；构造并校验新快照，不修改原状态。"""
    if all(getattr(state, key) == value for key, value in fields.items()):
        return state
    return WorkingState.model_validate({
        **state.model_dump(), **fields, "revision": state.revision + 1,
        "updated_at": max(utc_now(), state.updated_at),
    })


def _evidence_applicable(
    state: WorkingState, item: WorkItem,
    store: EvidenceStore | None, cwd: Path | None,
    validity: dict[str, str] | None = None,
) -> bool:
    """只检查引用、记录完整性和版本适用性，不判断历史执行成败。"""
    if store is None or cwd is None:
        return False
    refs = {ref.id: ref for ref in state.evidence}
    return bool(item.evidence_ids) and all(
        eid in refs
        and (validity.get(eid, "unknown") if validity is not None
             else store.check_evidence(refs[eid], cwd)) == "valid"
        for eid in item.evidence_ids
    )


def _verified(
    state: WorkingState, item: WorkItem,
    store: EvidenceStore | None, cwd: Path | None,
) -> bool:
    """提交已验证候选时，另行要求关联工具执行成功。"""
    refs = {ref.id: ref for ref in state.evidence}
    return _evidence_applicable(state, item, store, cwd) and all(
        refs[eid].outcome == "succeeded" for eid in item.evidence_ids
    )


def apply_state_changes(
    state: WorkingState, changes: StateChanges, *, expected_revision: int,
    evidence_store: EvidenceStore | None = None, cwd: Path | None = None,
) -> WorkingState:
    """按事项 ID 合并候选；任一校验失败则整批拒绝。"""
    if (
        type(expected_revision) is not int
        or expected_revision != state.revision
    ):
        raise StateRevisionError("工作状态版本不匹配，请重新读取")
    if not changes.model_fields_set:
        return state
    items = {item.id: item for item in state.items}
    for item in changes.items:
        if item.status == "verified" and not _verified(
            state, item, evidence_store, cwd,
        ):
            raise ValueError("已验证事项缺少成功且版本有效的证据")
        items[item.id] = item
    fields = changes.model_dump(exclude_unset=True, exclude={"items"})
    fields["items"] = tuple(items.values())
    return evolve_state(state, **fields)


def attach_evidence(
    state: WorkingState, item_id: str, evidence_ids, *, expected_revision: int,
) -> WorkingState:
    """关联已采集证据；不自动提升事项状态。"""
    item = next((item for item in state.items if item.id == item_id), None)
    if item is None:
        raise ValueError("工作事项不存在")
    if item.status == "verified":
        raise ValueError("更改已验证事项的证据需重新提交完整状态校验")
    updated = WorkItem.model_validate({
        **item.model_dump(), "evidence_ids": tuple(dict.fromkeys(
            [*item.evidence_ids, *evidence_ids],
        )),
    })
    return apply_state_changes(
        state, StateChanges(items=(updated,)),
        expected_revision=expected_revision,
    )


def refresh_evidence(
    state: WorkingState, store: EvidenceStore, cwd: Path,
    *, validity: dict[str, str] | None = None,
) -> WorkingState:
    """仅按证据适用性降级事项，保留历史执行结果和引用。"""
    items = tuple(
        WorkItem.model_validate({
            **item.model_dump(), "status": "needs_verification",
        }) if item.status == "verified" and not _evidence_applicable(
            state, item, store, cwd, validity,
        ) else item
        for item in state.items
    )
    return evolve_state(state, items=items)


def state_to_dict(state: WorkingState) -> dict:
    return state.model_dump(mode="json")


def state_from_dict(data: dict) -> WorkingState:
    """校验快照结构；当前版本核验由 StateStore.load_state 执行。"""
    return WorkingState.model_validate(data)


class StateStore:
    """每个任务/Agent 一个快照；单写者负责串行化，不宣称跨进程 CAS。"""

    def __init__(self, cwd: Path, task_id: str, agent_id: str) -> None:
        self.cwd = Path(cwd).resolve()
        self.evidence_store = EvidenceStore(cwd, task_id, agent_id)
        self.task_id, self.agent_id = task_id, agent_id
        self.path = storage_directory(cwd, task_id, agent_id) / "state.json"
        self.context_path = (
            storage_directory(cwd, task_id, agent_id) / "context.json"
        )

    def save_state(self, state: WorkingState) -> None:
        if (state.task_id, state.agent_id) != (self.task_id, self.agent_id):
            raise ValueError("不能保存其他任务或 Agent 的状态")
        atomic_write(self.path, state.model_dump_json())

    def load_state(self, *, cwd: Path | None = None) -> WorkingState | None:
        if not self.path.exists():
            return None
        state = WorkingState.model_validate_json(
            self.path.read_text(encoding="utf-8"),
        )
        if (state.task_id, state.agent_id) != (self.task_id, self.agent_id):
            raise ValueError("快照不属于当前任务或 Agent")
        return refresh_evidence(state, self.evidence_store, cwd or self.cwd)

    def save_context(
        self, contract: TaskContract, state: WorkingState, boundary: dict,
    ) -> None:
        """原子保存合同、状态和压缩边界的一份关联快照。"""
        if contract.task_id != self.task_id:
            raise ValueError("合同不属于当前任务")
        if (state.task_id, state.agent_id) != (self.task_id, self.agent_id):
            raise ValueError("状态不属于当前任务或 Agent")
        payload = {
            "schema_version": 1,
            "contract": contract_to_dict(contract),
            "state": state_to_dict(state),
            "boundary": dict(boundary),
        }
        atomic_write(self.context_path, json.dumps(
            payload, ensure_ascii=False, sort_keys=True,
        ))

    def load_context(self, *, cwd: Path | None = None):
        """读取关联快照；恢复时重新核验状态证据。"""
        if not self.context_path.exists():
            return None
        data = json.loads(self.context_path.read_text(encoding="utf-8"))
        if data.get("schema_version") != 1:
            raise ValueError("不支持的关联上下文格式版本")
        contract = contract_from_dict(data["contract"])
        state = state_from_dict(data["state"])
        if contract.task_id != self.task_id:
            raise ValueError("关联合同不属于当前任务")
        if (state.task_id, state.agent_id) != (self.task_id, self.agent_id):
            raise ValueError("关联状态不属于当前任务或 Agent")
        boundary = data.get("boundary")
        if not isinstance(boundary, dict):
            raise ValueError("关联边界格式错误")
        state = refresh_evidence(state, self.evidence_store, cwd or self.cwd)
        return contract, state, boundary
