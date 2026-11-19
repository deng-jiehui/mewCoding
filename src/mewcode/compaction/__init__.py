"""上下文压缩：estimate / offload / summarize 三件套 + Compactor 门面。

级联：L1 视图存盘（冻结）→ L2 LLM 摘要 → L2.5 被动重试 → L3 snip。
"""

from __future__ import annotations

import re
from pathlib import Path

from mewcode.agent.events import Compacted, StateWarning
from mewcode.compaction.estimate import TokenEstimator, est_messages, est_text
from mewcode.compaction.offload import Offloader, ContentReplacementState
from mewcode.compaction.summarize import (
    AUTO_MARGIN,
    MANUAL_MARGIN,
    Summarizer,
)

__all__ = [
    "AUTO_MARGIN",
    "MANUAL_MARGIN",
    "Compactor",
    "ContentReplacementState",
    "Offloader",
    "Summarizer",
    "TokenEstimator",
    "est_messages",
    "est_text",
]

_OVERFLOW_RE = re.compile(
    r"prompt.{0,12}too.{0,12}long|"
    r"context.{0,20}(length|window|tokens|exceed|overflow)|"
    r"too.{0,12}long|token.{0,12}limit",
    re.I,
)


def is_overflow_error(e: Exception) -> bool:
    """ProviderError 是否属于上下文超限（触发反应式压缩）。"""
    return bool(_OVERFLOW_RE.search(str(e)))


class Compactor:
    """压缩总控：before_request 每轮调用，返回视图 + 压缩事件。"""

    def __init__(
        self,
        cwd: Path,
        protocol: str,
        context_window: int,
        max_tokens: int,
    ) -> None:
        self.estimator = TokenEstimator(protocol, context_window, max_tokens)
        self.offloader = Offloader(cwd)
        self.summarizer = Summarizer(cwd)
        self.context_window = context_window
        self.max_tokens = max_tokens

    async def before_request(
        self, conv, provider, *, manual: bool = False, system=None,
        tools=None, reminder: str | None = None, tracker=None,
    ) -> tuple[list, list[Compacted | StateWarning]]:
        """每轮 stream 前：轻层视图 → 必要时重层 → 返回发送视图 + 事件。"""
        events: list[Compacted | StateWarning] = []
        margin = MANUAL_MARGIN if manual else AUTO_MARGIN

        est_conv = self.estimator.estimate_request(
            conv.messages, system=system, tools=tools, reminder=reminder,
        )
        view = self.offloader.apply_view(
            conv.messages, est_conv, self.context_window,
            evidence_store=tracker.evidence_store if tracker else None,
        )
        if self.offloader.newly_offloaded:
            events.append(Compacted(
                "offload",
                f"存盘 {self.offloader.newly_offloaded} 个工具结果",
            ))

        est_view = self.estimator.estimate_request(
            view, system=system, tools=tools, reminder=reminder,
        )
        if self.estimator.needs_compact(est_view, margin):
            kind = await self.summarizer.compact(
                conv, provider, self.offloader, self.estimator,
                manual=manual, tracker=tracker,
            )
            events.extend(StateWarning(text) for text in self.summarizer.warnings)
            if kind in ("summary", "snip"):
                # 历史已重建 → 重新生成视图与估算
                est_conv = self.estimator.estimate_request(
                    conv.messages, system=system, tools=tools,
                    reminder=reminder,
                )
                view = self.offloader.apply_view(
                    conv.messages, est_conv, self.context_window,
                    evidence_store=tracker.evidence_store if tracker else None,
                )
                events.append(Compacted(kind, self._detail(kind, conv)))
            elif kind == "skip":
                events.append(Compacted(
                    "skip", self.summarizer.warnings[-1]
                    if self.summarizer.warnings
                    else "刚压缩过且新增消息不足，跳过本次"
                ))
        elif manual:
            events.append(Compacted("skip", "未达压缩阈值"))
        final_est = self.estimator.estimate_request(
            view, system=system, tools=tools, reminder=reminder,
        )
        if self.estimator.needs_compact(final_est, margin):
            events.append(Compacted(
                "blocked",
                "压缩后必保留内容仍超过上下文预算，已停止发送请求",
            ))
        return view, events

    def observe_usage(self, usage: dict, msg_count: int, **kwargs) -> None:
        self.estimator.observe(usage, msg_count, **kwargs)

    @staticmethod
    def _detail(kind: str, conv) -> str:
        n = len(conv.messages)
        return (
            f"摘要完成，当前历史 {n} 条"
            if kind == "summary"
            else f"机械丢弃最旧消息，当前历史 {n} 条"
        )
