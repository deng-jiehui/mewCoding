"""恢复时采集本地事实；不解释修改意图，不同步其他会话。"""

from __future__ import annotations

import asyncio
import os
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from mewcode.context.evidence import RepoSnapshot, capture_repository

if TYPE_CHECKING:
    from mewcode.context.runtime import StateTracker
    from mewcode.memory.session import SessionStore

_LABELS = {
    "root": "仓库路径", "branch": "分支", "head": "HEAD",
    "worktree": "工作树", "files": "关联文件",
}


async def checkpoint_environment(
    store: SessionStore, cwd: Path, tracker: StateTracker | None = None,
) -> None:
    """每次执行结束采集一次；切换会话后不将迟到基准写入新会话。"""
    from mewcode.memory.session import history_digest

    target = store.path
    digest = history_digest(store._conv.messages)
    paths = set()
    if tracker is not None:
        paths.update(tracker.state.modified_files)
        paths.update(
            file.path for ref in tracker.state.evidence
            for file in ref.after.files
        )
    snapshot = await asyncio.to_thread(capture_repository, cwd, paths=paths)
    if (target != store.path
            or history_digest(store._conv.messages) != digest):
        raise ValueError("环境采集期间会话已变化，未保存迟到基准")
    if not store.save_environment(snapshot):
        raise OSError("环境基准未成功写入会话存档")


@dataclass(frozen=True)
class RecoveryReport:
    """一次恢复预检结果；未知不等于一致。"""

    previous: RepoSnapshot | None
    current: RepoSnapshot | None
    differences: tuple[str, ...] = ()
    changed_files: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    evidence: tuple[tuple[str, str], ...] = ()
    needs_verification: tuple[str, ...] = ()
    evidence_total: int = 0

    @property
    def path_changed(self) -> bool:
        return "root" in self.differences

    @property
    def status(self) -> str:
        if self.differences:
            return "changed"
        if (self.previous is None or self.current is None or self.warnings
                or (self.current.worktree_hash is None
                    and not self.current.files)):
            return "unknown"
        return "unchanged"

    def summary(self) -> str:
        lines = ["恢复环境检查：" + {
            "changed": "发现变化", "unknown": "无法完整判断",
            "unchanged": "已检查范围内未发现变化",
        }[self.status]]
        if self.previous is not None:
            lines.append(f"基准采集时间：{self.previous.captured_at.isoformat()}")
        if self.current is not None:
            lines.append(f"本次采集时间：{self.current.captured_at.isoformat()}")
        if self.previous is not None and self.current is not None:
            for key in ("root", "branch", "head"):
                before = getattr(self.previous, key) or "（无）"
                after = getattr(self.current, key) or "（无）"
                lines.append(f"{_LABELS[key]}：{before} → {after}")
            if "worktree" in self.differences:
                lines.append("工作树：指纹已变化（包含暂存区及未忽略文件）")
            if self.current.worktree_hash is None:
                lines.append("非 Git 检查仅覆盖已记录文件，未跟踪其他文件")
        if self.changed_files:
            lines.append("关联文件变化：" + "、".join(self.changed_files[:8]))
            if len(self.changed_files) > 8:
                lines.append(f"另有 {len(self.changed_files) - 8} 个关联文件变化")
        lines.extend(self.warnings)
        if self.evidence:
            counts = {
                status: sum(value == status for _, value in self.evidence)
                for status in ("valid", "stale", "unavailable", "unknown")
            }
            lines.append(
                "证据适用性：" + "，".join(
                    f"{name} {counts[status]}" for status, name in (
                        ("valid", "有效"), ("stale", "过期"),
                        ("unavailable", "不可读"), ("unknown", "未知"),
                    )
                )
            )
        if self.evidence_total > len(self.evidence):
            lines.append(
                f"检查关联事项及最近证据 {len(self.evidence)} 条；"
                f"另有 {self.evidence_total - len(self.evidence)} 条历史证据未逐条核验"
            )
        if self.needs_verification:
            lines.append("待重验事项：" + "、".join(self.needs_verification[:8]))
        lines.append(
            "检查未执行测试，不代表当前测试通过；"
            "未检查远程服务、数据库及环境变量，不推断变化来源或用户意图。"
        )
        return "\n".join(lines)

    def reminder(self) -> str:
        root = ET.Element("resume-check", {"source": "local-runtime"})
        ET.SubElement(root, "environment", {"status": self.status}).text = (
            self.summary()
        )
        index = ET.SubElement(root, "evidence", {
            "checked": str(len(self.evidence)),
            "total": str(self.evidence_total),
        })
        # 优先暴露失效引用，避免大量有效证据挤掉重要变化。
        selected = sorted(self.evidence, key=lambda item: item[1] == "valid")
        for evidence_id, status in selected[:8]:
            ET.SubElement(index, "ref", {
                "id": evidence_id, "validity": status,
            })
        for item_id in self.needs_verification[:8]:
            ET.SubElement(root, "needs-verification", {"item-id": item_id})
        return ET.tostring(root, encoding="unicode")


async def inspect_environment(
    store: SessionStore, path: Path, cwd: Path,
) -> RecoveryReport:
    """只读预检；确认通过前不激活会话、不写历史和状态。"""
    previous = current = None
    warnings = []
    try:
        previous = await asyncio.to_thread(store.load_environment, path)
        if previous is None:
            warnings.append("缺少与当前历史关联的环境基准，不能判断历史环境一致")
    except (OSError, ValueError) as exc:
        warnings.append(f"环境基准不可用：{exc}")
    try:
        current = await asyncio.to_thread(
            capture_repository, cwd,
            paths=[file.path for file in previous.files] if previous else (),
        )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        warnings.append(f"当前环境采集失败：{exc}")
    differences, changed_files = [], []
    if previous is not None and current is not None:
        if os.path.normcase(previous.root) != os.path.normcase(current.root):
            differences.append("root")
        for key in ("branch", "head"):
            if getattr(previous, key) != getattr(current, key):
                differences.append(key)
        if previous.worktree_hash != current.worktree_hash:
            differences.append("worktree")
        old_files = {f.path: f.sha256 for f in previous.files}
        new_files = {f.path: f.sha256 for f in current.files}
        changed_files = [
            p for p in old_files if old_files[p] != new_files.get(p)
        ]
        if changed_files:
            differences.append("files")
    return RecoveryReport(
        previous, current, tuple(differences), tuple(changed_files),
        tuple(warnings),
    )


async def check_restored_state(
    report: RecoveryReport, tracker: StateTracker, cwd: Path,
) -> RecoveryReport:
    """复用已有证据核验；只检查事项关联引用及最近八条结果。"""
    from mewcode.context.state import refresh_evidence

    wanted = {
        eid for item in tracker.state.items
        if item.status in {"verified", "needs_verification"}
        for eid in item.evidence_ids
    }
    wanted.update(ref.id for ref in tracker.state.evidence[-8:])
    refs = {ref.id: ref for ref in tracker.state.evidence}

    def check():
        try:
            current = capture_repository(cwd, paths={
                file.path for eid in wanted if eid in refs
                for file in refs[eid].after.files
            }) if wanted else None
        except (OSError, ValueError, subprocess.SubprocessError):
            return tuple((eid, "unavailable") for eid in sorted(wanted))
        return tuple(
            (eid, tracker.evidence_store.check_evidence(
                refs[eid], cwd, current=current,
            )
             if eid in refs else "unavailable")
            for eid in sorted(wanted)
        )

    evidence = await asyncio.to_thread(check)
    tracker.state = refresh_evidence(
        tracker.state, tracker.evidence_store, cwd, validity=dict(evidence),
    )
    warnings = list(report.warnings)
    try:
        await asyncio.to_thread(tracker.store.save_state, tracker.state)
    except (OSError, ValueError) as exc:
        warnings.append(f"恢复后状态保存失败：{exc}")
    return replace(
        report, evidence=evidence, evidence_total=len(refs),
        needs_verification=tuple(
            item.id for item in tracker.state.items
            if item.status == "needs_verification"
        ), warnings=tuple(warnings),
    )
