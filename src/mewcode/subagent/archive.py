"""子 Agent 存档的内部装配；消息协议沿用 SessionStore。"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from pathlib import Path

from mewcode.context.evidence import atomic_write
from mewcode.memory.session import SessionStore, history_digest

_AGENT_ID = re.compile(r"agent-[0-9a-f]{32}\Z")
_CONFIG_FIELDS = (
    "model", "protocol", "max_tokens", "context_window", "thinking_budget",
    "max_iterations", "cache_prompt", "request_timeout",
)


def directory(parent_store: SessionStore) -> Path | None:
    if parent_store.path is None:
        return None
    return parent_store.path.parent / parent_store.session_id / "subagents"


def read_records(root: Path, parent_id: str) -> dict:
    path = root / "tasks.json"
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or data.get("schema_version") != 1
            or data.get("parent_session_id") != parent_id
            or not isinstance(data.get("agents"), dict)):
        raise ValueError("子任务索引版本或所属会话不匹配")
    return data["agents"]


def context_digest(tracker) -> str | None:
    path = tracker.store.context_path
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save_handle(handle) -> None:
    """单事件循环内合并后原子替换索引，不序列化密钥及运行对象。"""
    if handle.session_store is None:
        return
    try:
        root = handle.session_store.path.parent
        records = read_records(root, handle.task_id)
        role = dataclasses.asdict(handle.role) if handle.role else None
        if role is not None:
            role["source"] = str(role["source"])
        refs = handle.state_tracker.state.evidence
        records[handle.agent_id] = {
            "agent_id": handle.agent_id,
            "parent_agent_id": handle.parent_agent_id,
            "task_ref": handle.task_ref,
            "name": handle.name,
            "kind": handle.kind,
            "task_kind": handle.task_kind,
            "title": handle.title,
            "status": handle.status,
            "result": handle.result,
            "error": handle.error,
            "usage": handle.usage,
            "compression": handle.compression,
            "tool_count": handle.tool_count,
            "cwd": str(handle.ctx.cwd),
            "worktree": str(handle.worktree) if handle.worktree else None,
            "role": role,
            "config": {
                key: getattr(handle.config, key) for key in _CONFIG_FIELDS
            },
            "system": [dataclasses.asdict(b) for b in handle.system],
            "tools": [dataclasses.asdict(s) for s in handle.specs],
            "max_iterations": handle.max_iterations,
            "evidence_ids": [ref.id for ref in refs[-8:]],
            "inherited_evidence": {
                key: {"task_id": store.task_id, "agent_id": store.agent_id}
                for key, store in (handle.ctx.evidence_sources or {}).items()
            },
            "context_digest": (
                context_digest(handle.state_tracker)
                if handle.state_tracker.snapshot_boundary is not None else None
            ),
            "history_count": len(handle.conv.messages),
            "history_digest": history_digest(handle.conv.messages),
            "summarizer": {
                "last_compact_len": (
                    handle.compactor.summarizer.last_compact_len
                ),
                "failures": handle.compactor.summarizer.failures,
                "breaker_open": handle.compactor.summarizer.breaker_open,
            },
        }
        atomic_write(root / "tasks.json", json.dumps({
            "schema_version": 1,
            "parent_session_id": handle.task_id,
            "agents": records,
        }, ensure_ascii=False))
    except (OSError, ValueError, TypeError) as exc:
        handle.deps.emit(f"[subagent] 状态存档失败：{exc}")


def valid_record(agent_id: str, record: dict) -> None:
    if (not _AGENT_ID.fullmatch(agent_id)
            or not isinstance(record, dict)
            or record.get("agent_id") != agent_id
            or record.get("kind") not in {"fork", "role"}):
        raise ValueError("子 Agent 存档身份无效")


async def restore_handle(record: dict, deps, parent_store: SessionStore):
    """续跑时重建运行对象并追加本地检查，不调用模型和业务工具。"""
    from mewcode.compaction import Compactor
    from mewcode.context.evidence import EvidenceStore
    from mewcode.context.runtime import StateTracker
    from mewcode.context.recovery import (
        inspect_environment, check_restored_state,
    )
    from mewcode.conversation import Conversation
    from mewcode.providers.base import ReminderBlock, SystemBlock
    from mewcode.subagent.model import AgentRole
    from mewcode.subagent.runner import (
        SubAgentHandle, _attach_tools, _sub_ctx,
    )

    agent_id = record["agent_id"]
    valid_record(agent_id, record)
    saved_cfg = record["config"]
    if saved_cfg["protocol"] != deps.config.protocol:
        raise ValueError("当前协议与子 Agent 存档不一致")
    cfg = dataclasses.replace(
        deps.config, **{k: saved_cfg[k] for k in _CONFIG_FIELDS},
    )
    cwd = Path(record["cwd"])
    if not cwd.is_dir():
        raise ValueError(f"子任务执行目录已不存在：{cwd}")
    saved_role = record.get("role")
    role = None
    if saved_role:
        saved_role = dict(saved_role)
        saved_role["source"] = Path(saved_role["source"])
        role = AgentRole(**saved_role)
    saved_tools = record["tools"]
    for spec in saved_tools:
        tool = deps.registry.get(spec["name"])
        if spec["name"] == "read_evidence":
            continue
        if tool is None or tool.parameters != spec["parameters"]:
            raise ValueError(f"恢复所需工具缺失或接口已变更：{spec['name']}")
    conv = Conversation()
    root = directory(parent_store)
    store = SessionStore(cwd, directory=root, on_warning=deps.emit)
    msgs, path, warns = store.load_path(root / f"{agent_id}.jsonl")
    report = await inspect_environment(store, path, cwd)
    if report.path_changed:
        raise ValueError("子任务所属仓库路径已变化，需检查执行目录后重新启动任务")
    for warning in warns:
        deps.emit(f"[subagent] {agent_id}: {warning}")
    conv.replace_range(0, 0, msgs)
    store.activate(path)
    store.bind(conv)
    conv.listener = store
    task_id = parent_store.session_id
    storage_root = parent_store.path.parent.parent.parent
    tracker = StateTracker(storage_root, task_id, agent_id)
    try:
        count = record.get("history_count", 0)
        expected_history = record.get("history_digest")
        if (len(msgs) < count
                or history_digest(msgs[:count]) != expected_history):
            raise ValueError("JSONL 与任务记录不一致，保留可读取的历史并重新核验")
        if record.get("context_digest") != context_digest(tracker):
            raise ValueError("历史与压缩快照未共同确认，保留 JSONL 中的历史提醒")
        await tracker.restore_context(cwd=cwd)
    except (OSError, ValueError) as exc:
        report = dataclasses.replace(
            report, warnings=(
                *report.warnings, f"上下文快照恢复失败：{exc}",
            ),
        )
        # 不将未确认的合同拼入历史；客观执行事实仍可单独恢复。
        state = tracker.store.load_state(cwd=cwd)
        if state is not None:
            tracker.state = state
    report = await check_restored_state(report, tracker, cwd)
    conv.add("user", [ReminderBlock(report.reminder())])
    deps.emit(f"[subagent {agent_id}] {report.summary()}")
    allowed = frozenset(spec["name"] for spec in saved_tools)
    ctx = _sub_ctx(
        record["name"], record["kind"],
        role.permission_mode if role else "default", allowed, deps,
        fork_marker=record["kind"] == "fork", cwd=cwd,
    )
    ctx.evidence_store = tracker.evidence_store
    ctx.evidence_sources = {
        key: EvidenceStore(storage_root, origin["task_id"], origin["agent_id"])
        for key, origin in record.get("inherited_evidence", {}).items()
        if origin["task_id"] == task_id
    }
    provider = (
        deps.provider if all(
            getattr(cfg, key) == getattr(deps.config, key)
            for key in _CONFIG_FIELDS
        )
        else deps.provider_factory(cfg)
    )
    handle = SubAgentHandle(
        name=record["name"], kind=record["kind"], conv=conv, ctx=ctx,
        deps=deps, role=role, provider=provider,
        system=[SystemBlock(**b) for b in record["system"]],
        specs=[], max_iterations=record["max_iterations"],
        agent_id=agent_id, task_id=task_id,
        parent_agent_id=record["parent_agent_id"], config=cfg,
        state_tracker=tracker, session_store=store,
        compactor=Compactor(
            cwd, cfg.protocol, cfg.context_window, cfg.max_tokens,
        ),
        task_ref=record.get("task_ref"), task_kind=record["task_kind"],
        title=record["title"], status=record["status"],
        usage=record["usage"], compression=record["compression"],
        tool_count=record["tool_count"], result=record.get("result"),
        error=record.get("error"),
        worktree=Path(record["worktree"]) if record.get("worktree") else None,
    )
    _attach_tools(handle, allowed)
    saved = record.get("summarizer", {})
    handle.compactor.summarizer.last_compact_len = saved.get(
        "last_compact_len", 0,
    )
    handle.compactor.summarizer.failures = saved.get("failures", 0)
    handle.compactor.summarizer.breaker_open = saved.get("breaker_open", False)
    return handle
