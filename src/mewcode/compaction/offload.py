"""第一层·轻量预防：超大工具结果存盘，视图留冻结预览。

设计前提：conv 历史永不修改；本模块只产"视图"（替换后的消息副本）。
决策冻结（spec §2）：seen_ids 双向冻结、replacements 同 str 复用、
先落盘后入账本、同 id 同轮只评估一次。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from mewcode.compaction.estimate import est_text
from mewcode.providers.base import Message, ToolResultBlock

if TYPE_CHECKING:
    from mewcode.context.evidence import EvidenceStore

OFFLOAD_SINGLE = 5_000       # 单块阈值（est token，≈15K 字符）
OFFLOAD_TOTAL = 10_000       # 单条消息内未冻结块合计阈值（est token）
EXEMPT_TAIL = 2              # 末尾 N 条含工具结果消息豁免（本轮刚产出）
ACTIVATE_RATIO = 0.5         # est < 窗口*50% 不做新评估（保前缀缓存）
STORE_DIR = ".mewcode/tool-results"
_PREVIEW_HEAD = 200

_SAFE_ID = re.compile(r"[^\w.\-]+")


def _safe_id(tool_use_id: str) -> str:
    return _SAFE_ID.sub("_", tool_use_id)


def _block_key(block: ToolResultBlock) -> str:
    """有统一证据时按证据 ID 冻结，否则兼容旧的调用 ID。"""
    return block.evidence_id or block.tool_use_id


@dataclass
class ContentReplacementState:
    seen_ids: set[str] = field(default_factory=set)
    replacements: dict[str, str] = field(default_factory=dict)


class Offloader:
    def __init__(self, cwd: Path) -> None:
        self.state = ContentReplacementState()
        self._dir = Path(cwd) / STORE_DIR
        self.newly_offloaded = 0  # 本轮新存盘块数（供 Compacted 事件）

    def apply_view(
        self,
        messages: list[Message],
        est_total: int,
        context_window: int,
        *,
        evidence_store: "EvidenceStore | None" = None,
    ) -> list[Message]:
        """返回发往 API 的视图；conv 原件不变。

        冻结替换永远生效（前缀稳定）；新块评估仅在压力 ≥ 激活门时进行。
        """
        self.newly_offloaded = 0
        evaluate = est_total >= context_window * ACTIVATE_RATIO
        tr_idx = [
            i
            for i, m in enumerate(messages)
            if isinstance(m.content, list)
            and any(isinstance(b, ToolResultBlock) for b in m.content)
        ]
        exempt = set(tr_idx[-EXEMPT_TAIL:])

        out: list[Message] = []
        for i, msg in enumerate(messages):
            content = msg.content
            if not isinstance(content, list) or i in exempt:
                out.append(msg)
                continue
            new_content = list(content)
            cands: list[tuple[int, ToolResultBlock, int]] = []
            for j, b in enumerate(content):
                if not isinstance(b, ToolResultBlock):
                    continue
                key = _block_key(b)
                frozen = self.state.replacements.get(key)
                if frozen is not None:
                    new_content[j] = ToolResultBlock(
                        b.tool_use_id, frozen, b.is_error, b.evidence_id,
                    )
                elif key in self.state.seen_ids or not evaluate:
                    continue  # 冻结保留 / 无压力不评估 → 原样透传
                else:
                    cands.append((j, b, est_text(b.content)))

            if cands:
                self._decide(cands, new_content, evidence_store)
            if new_content != content:
                out.append(Message(msg.role, new_content, msg.message_id))
            else:
                out.append(msg)
        return out

    def _decide(
        self,
        cands: list[tuple[int, ToolResultBlock, int]],
        new_content: list,
        evidence_store: "EvidenceStore | None",
    ) -> None:
        """单轮内对每个未评估 id 决策一次：先单阈值，再聚合降序补足。"""
        big = [c for c in cands if c[2] > OFFLOAD_SINGLE]
        rest = sorted(
            (c for c in cands if c[2] <= OFFLOAD_SINGLE),
            key=lambda c: -c[2],
        )
        total = sum(e for _, _, e in rest)
        while total > OFFLOAD_TOTAL and rest:
            big.append(rest.pop(0))
            total = sum(e for _, _, e in rest)

        for j, b, _ in big:
            preview = self._offload(b, evidence_store)  # 先落盘或复用证据
            if preview is None:
                continue  # F5-b：落盘失败双不记，下轮重评
            new_content[j] = ToolResultBlock(
                b.tool_use_id, preview, b.is_error, b.evidence_id,
            )
            key = _block_key(b)
            self.state.seen_ids.add(key)
            self.state.replacements[key] = preview
            self.newly_offloaded += 1
        for _, b, _ in rest:
            self.state.seen_ids.add(_block_key(b))

    def _offload(
        self, b: ToolResultBlock, evidence_store: "EvidenceStore | None",
    ) -> str | None:
        """复用证据正文；无统一证据时兼容旧的工具结果存盘。"""
        if b.evidence_id is not None:
            if evidence_store is None:
                return None
            try:
                content = evidence_store.read_evidence(b.evidence_id).content
            except (OSError, ValueError):
                return None
            head = content[:_PREVIEW_HEAD]
            return (
                f'{head}…（完整结果证据 {b.evidence_id}，'
                "需要全文请调用 read_evidence）"
            )
        path = self._dir / f"{_safe_id(b.tool_use_id)}.txt"
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            path.write_text(b.content, encoding="utf-8")
        except OSError:
            return None
        rel = f"{STORE_DIR}/{path.name}"
        head = b.content[:_PREVIEW_HEAD]
        return (
            f"{head}…（完整结果已存盘 {rel}，需要全文请 read_file）"
        )

    def forget(self, ids: set[str]) -> None:
        """摘要/snip 删除消息后清理账本（消息已亡，账本不留死账）。"""
        self.state.seen_ids -= ids
        for i in ids:
            self.state.replacements.pop(i, None)
