"""合同纯函数：先校验，再返回新快照，不修改原对象或写入文件。"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import uuid4

from mewcode.context.model import (
    SOURCE_PRIORITY,
    ContractConflict,
    ContractUpdate,
    Requirement,
    RequirementChange,
    RequirementSource,
    TaskContract,
    bind_source,
    utc_now,
)


class ContractRevisionError(ValueError):
    """调用方持有的版本已经过期，应重新读取后再提交。"""


def create_contract(task_id: str) -> TaskContract:
    """创建空合同；任务 ID 由运行时绑定，不推断任务语义。"""
    now = utc_now()
    return TaskContract(task_id=task_id, created_at=now, updated_at=now)


def apply_changes(
    contract: TaskContract,
    source: RequirementSource,
    changes: Sequence[RequirementChange],
    *,
    expected_revision: int,
) -> ContractUpdate:
    """应用一批变更；格式错误整批拒绝，优先级冲突逐项返回。

    这是快照版本检查，不是持久化 CAS；接线层仍需串行化读改写。
    """
    if (
        type(expected_revision) is not int
        or expected_revision != contract.revision
    ):
        raise ContractRevisionError("合同版本不匹配，请重新读取后再更新")
    changes = tuple(changes)
    if not changes:
        return ContractUpdate(contract=contract)
    sources: dict[str, RequirementSource] = {}
    for item in contract.requirements:
        for origin in (item.source, item.updated_by):
            if origin is not None:
                bind_source(sources, origin)
    source = bind_source(sources, source)
    for change in changes:
        if change.source_quote not in source.text:
            raise ValueError("候选引用不在运行时绑定的来源文本中")

    items = list(contract.requirements)
    applied: list[str] = []
    conflicts: list[ContractConflict] = []
    now = max(utc_now(), contract.updated_at)
    for change in changes:
        target = None
        if change.target_id is not None:
            target = next((r for r in items if r.id == change.target_id), None)
            if target is None or target.status != "active":
                raise ValueError("目标要求不存在或已经失效")
            if (
                SOURCE_PRIORITY[source.kind]
                < SOURCE_PRIORITY[target.source.kind]
            ):
                conflicts.append(ContractConflict(
                    change=change, reason="lower_priority",
                ))
                continue

        if change.operation == "add" and any(
            r.status == "active" and r.kind == change.kind
            and r.text == change.text and r.source == source
            and r.source_quote == change.source_quote
            for r in items
        ):
            continue

        if target is not None:
            status = (
                "withdrawn" if change.operation == "withdraw"
                else "superseded"
            )
            ended = Requirement.model_validate({
                **target.model_dump(), "status": status,
                "updated_by": source, "update_quote": change.source_quote,
                "updated_at": now,
            })
            items[items.index(target)] = ended
        if change.operation == "withdraw":
            applied.append(target.id)
        else:
            new = Requirement(
                id="req-" + uuid4().hex,
                kind=change.kind, text=change.text, source=source,
                source_quote=change.source_quote,
                supersedes=target.id if target else None,
                created_at=now, updated_at=now,
            )
            items.append(new)
            applied.append(new.id)

    updated = contract
    if applied:
        updated = TaskContract.model_validate({
            **contract.model_dump(), "requirements": tuple(items),
            "revision": contract.revision + 1, "updated_at": now,
        })
    return ContractUpdate(
        contract=updated, applied=tuple(applied), conflicts=tuple(conflicts),
    )


def update_contract(
    contract: TaskContract | None,
    *,
    task_id: str,
    source: RequirementSource,
    changes: Sequence[RequirementChange],
    expected_revision: int,
) -> ContractUpdate:
    """模型工具的内部入口：首次有效写入创建合同，再返回完整快照。

    本函数不注册模型工具，也不保存合同；调用方仅在成功返回后发布新快照。
    """
    if contract is not None and contract.task_id != task_id:
        raise ValueError("不能更新其他任务的合同")
    if contract is None and not changes:
        raise ValueError("首次更新至少需要一条有效要求")
    return apply_changes(
        contract if contract is not None else create_contract(task_id),
        source, changes, expected_revision=expected_revision,
    )


def effective_requirements(contract: TaskContract) -> tuple[Requirement, ...]:
    """返回有效要求；历史记录继续留在合同快照中。"""
    return tuple(r for r in contract.requirements if r.status == "active")


def to_dict(contract: TaskContract) -> dict:
    """生成独立且可直接 JSON 编码的数据，日期使用带时区字符串。"""
    return contract.model_dump(mode="json")


def from_dict(data: dict) -> TaskContract:
    """校验格式、来源引用、时间和替代链后恢复快照。"""
    return TaskContract.model_validate(data)
