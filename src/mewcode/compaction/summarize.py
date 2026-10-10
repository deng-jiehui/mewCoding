"""第二层·重量兜底：LLM 结构化摘要 + snip 降级 + 熔断/迟滞。

摘要调用 stream(tools=[]) 产 <analysis> 草稿 + <summary> 正式稿，草稿即弃。
摘要失败/熔断 → snip 机械降级（非 LLM 兜底，永不失败）。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from mewcode.compaction.estimate import est_message
from mewcode.compaction.offload import _SAFE_ID, Offloader
from mewcode.errors import ProviderError
from mewcode.providers.base import (
    Done,
    Message,
    Provider,
    ReminderBlock,
    TextBlock,
    TextDelta,
    ToolResultBlock,
    ToolUseBlock,
)

if TYPE_CHECKING:
    from mewcode.compaction.estimate import TokenEstimator
    from mewcode.conversation import Conversation

TAIL_MIN_MSGS = 5
TAIL_TOKENS = 10_000       # est token
RENDER_CAP = 150_000       # 渲染给摘要模型的文本上限（字符）
RENDER_FILE_CAP = 15_000   # 恢复文件单文件上限（字符 ≈5K tok）
AUTO_MARGIN = 13_000
MANUAL_MARGIN = 3_000
BREAKER_LIMIT = 3
RECENT_FILES_MAX = 5
HYSTERESIS_NEW_MSGS = 5    # 距上次压缩新增 <N 条且仍超 → 迟滞跳过

SUMMARY_SYSTEM = """你是对话压缩器。你的输出只用于给 AI 编程助手恢复上下文。禁止调用任何工具，只输出文本。

先用 <analysis> 标签写分析草稿（逐段梳理对话、找出要点），草稿不会保留。
再用 <summary> 标签写正式摘要（用与用户相同的语言），按以下固定结构组织：
1. 背景与目标
2. 关键决策与约定
3. 重要发现
4. 已完成事项
5. 未完成事项
6. 相关文件与代码位置"""

_SUMMARY_RE = re.compile(r"<summary>(.*?)</summary>", re.S)
_ANALYSIS_RE = re.compile(r"<analysis>.*?</analysis>", re.S)


def _has_tool_result(m: Message) -> bool:
    return isinstance(m.content, list) and any(
        isinstance(b, ToolResultBlock) for b in m.content
    )


def _tool_result_ids(messages: list[Message]) -> set[str]:
    return {
        b.tool_use_id
        for m in messages
        if isinstance(m.content, list)
        for b in m.content
        if isinstance(b, ToolResultBlock)
    }


def split_point(messages: list[Message]) -> int:
    """保留段起始索引：尾部 ≥TAIL_MIN_MSGS 条且 ≥TAIL_TOKENS est。

    配对保护：保留段首条含 ToolResultBlock 则继续前移，把对应
    assistant(ToolUse) 消息也纳入——孤悬 tool_result 会 API 400。
    """
    n, count, total = len(messages), 0, 0
    i = n
    while i > 0 and (count < TAIL_MIN_MSGS or total < TAIL_TOKENS):
        i -= 1
        count += 1
        total += est_message(messages[i])
    while i > 0 and _has_tool_result(messages[i]):
        i -= 1
    return i


def render_for_summary(messages: list[Message], marked_ids: set[str]) -> str:
    """旧段文本化喂摘要模型；已存盘块加标记让摘要收录文件路径。"""
    lines: list[str] = []
    for m in messages:
        content = m.content
        if isinstance(content, str):
            lines.append(f"{m.role}: {content}")
            continue
        for b in content:
            if isinstance(b, TextBlock):
                lines.append(f"{m.role}: {b.text}")
            elif isinstance(b, ToolUseBlock):
                lines.append(
                    f"{m.role} 调用工具 {b.name}: {str(b.input)[:300]}"
                )
            elif isinstance(b, ToolResultBlock):
                body = b.content
                if b.tool_use_id in marked_ids:
                    body = (
                        "[注：该结果全文已存盘至 "
                        f".mewcode/tool-results/"
                        f"{_SAFE_ID.sub('_', b.tool_use_id)}.txt]\n{body}"
                    )
                lines.append(f"工具结果: {body[:800]}")
    text = "\n".join(lines)
    if len(text) > RENDER_CAP:
        half = RENDER_CAP // 2
        cut = len(text) - RENDER_CAP
        text = f"{text[:half]}\n…[省略 {cut} 字符]…\n{text[-half:]}"
    return text


def recent_read_files(
    messages: list[Message], limit: int = RECENT_FILES_MAX
) -> list[str]:
    """被摘要段里 read_file 的 path，按最近顺序去重 ≤limit。"""
    seen: list[str] = []
    for m in reversed(messages):
        if not isinstance(m.content, list):
            continue
        for b in m.content:
            if (
                isinstance(b, ToolUseBlock)
                and b.name == "read_file"
                and isinstance(b.input, dict)
            ):
                p = str(b.input.get("path") or "")
                if p and p not in seen:
                    seen.append(p)
                    if len(seen) >= limit:
                        return seen
    return seen


def _summary_text(chunks: list[str]) -> str | None:
    """取 <summary> 内文；无标签则剥掉 <analysis> 草稿取全文兜底。"""
    raw = "".join(chunks)
    m = _SUMMARY_RE.search(raw)
    if m:
        return m.group(1).strip() or None
    fallback = _ANALYSIS_RE.sub("", raw).strip()
    return fallback or None


class Summarizer:
    """L2 摘要 + L3 snip 降级；熔断（3 连挂）与迟滞（防重复触发）。"""

    def __init__(self, cwd: Path) -> None:
        self._cwd = Path(cwd)
        self.failures = 0
        self.breaker_open = False
        self.last_compact_len = 0

    async def compact(
        self,
        conv: "Conversation",
        provider: Provider,
        offloader: Offloader,
        estimator: "TokenEstimator",
        *,
        manual: bool = False,
    ) -> str | None:
        """返回 "summary" | "snip" | "skip"(迟滞) | None(无可压)。"""
        messages = conv.messages
        i = split_point(messages)
        if i <= 0:
            return None
        old = messages[:i]

        if self.breaker_open and not manual:
            return self._snip(conv, old, offloader, estimator)
        if not manual and self._hysteresis(len(messages)):
            return "skip"

        summary = await self._llm_summary(old, provider, offloader)
        if summary is None:
            self.failures += 1
            if self.failures >= BREAKER_LIMIT:
                self.breaker_open = True
            return self._snip(conv, old, offloader, estimator)

        self.failures = 0
        self.breaker_open = False

        boundary = (
            "对话已被压缩。以下是早前对话的摘要（供继续工作参考）：\n\n"
            f"{summary}\n\n——压缩边界——\n"
            "需要文件细节请用 read_file 重新读取，勿凭摘要脑补代码。"
        )
        stored = sorted(
            _SAFE_ID.sub("_", t) + ".txt"
            for t in _tool_result_ids(old)
            if t in offloader.state.replacements
        )
        if stored:
            boundary += (
                "\n早前工具结果全文存盘（摘要未覆盖的细节可查）：\n"
                + "\n".join(f".mewcode/tool-results/{n}" for n in stored)
            )

        new_msgs: list[Message] = [
            Message("user", [ReminderBlock(boundary)])
        ]
        files_msg = self._files_message(recent_read_files(old))
        if files_msg is not None:
            new_msgs.append(files_msg)

        conv.replace_range(0, i, new_msgs)
        offloader.forget(_tool_result_ids(old))
        estimator.reset_anchor()
        self.last_compact_len = len(conv.messages)
        return "summary"

    def _hysteresis(self, msg_len: int) -> bool:
        return (
            self.last_compact_len > 0
            and msg_len - self.last_compact_len < HYSTERESIS_NEW_MSGS
        )

    async def _llm_summary(
        self,
        old: list[Message],
        provider: Provider,
        offloader: Offloader,
    ) -> str | None:
        rendered = render_for_summary(
            old, set(offloader.state.replacements)
        )
        prompt = Message(
            "user",
            "以下是早前对话的原文记录，请按系统提示要求压缩：\n\n" + rendered,
        )
        chunks: list[str] = []
        try:
            async for ev in provider.stream(
                [prompt], system=SUMMARY_SYSTEM, tools=[]
            ):
                if isinstance(ev, TextDelta):
                    chunks.append(ev.text)
                elif isinstance(ev, Done):
                    break
        except (ProviderError, OSError):
            return None
        return _summary_text(chunks)

    def _files_message(self, paths: list[str]) -> Message | None:
        """恢复最近访问文件——读当前磁盘内容（非旧快照），≤15K 字符/个。"""
        parts: list[str] = []
        for p in paths:
            try:
                text = Path(p).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            parts.append(f"=== {p} ===\n{text[:RENDER_FILE_CAP]}")
        if not parts:
            return None
        body = (
            "压缩后恢复的最近访问文件（当前磁盘内容）：\n\n" + "\n\n".join(parts)
        )
        return Message("user", [ReminderBlock(body)])

    def _snip(
        self,
        conv: "Conversation",
        old: list[Message],
        offloader: Offloader,
        estimator: "TokenEstimator",
    ) -> str:
        """非 LLM 兜底：机械丢弃被摘要段，头部插诚实边界消息。"""
        removed_ids = _tool_result_ids(old)
        note = Message(
            "user",
            [
                ReminderBlock(
                    f"早前 {len(old)} 条消息因上下文不足被直接移除"
                    "（未生成摘要）。需要早前信息请坦白告知用户已丢失，"
                    "或重新读取相关文件。"
                )
            ],
        )
        conv.replace_range(0, len(old), [note])
        offloader.forget(removed_ids)
        estimator.reset_anchor()
        return "snip"
