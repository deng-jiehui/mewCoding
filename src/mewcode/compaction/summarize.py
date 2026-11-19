"""第二层·重量兜底：LLM 结构化摘要 + snip 降级 + 熔断/迟滞。

启用任务快照时，摘要调用通过两个专用工具提交候选并由本地校验。
未启用观察器的兼容路径仍接受旧摘要文本，草稿即弃。
摘要失败/熔断 → snip 机械降级（非 LLM 兜底，永不失败）。
"""

from __future__ import annotations

import re
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING

from mewcode.compaction.estimate import est_message
from mewcode.compaction.offload import _SAFE_ID, Offloader
from mewcode.context.policy import SummaryCandidate, parse_summary_output
from mewcode.context.summary_tools import parse_tool_candidates, summary_tools
from mewcode.errors import ProviderError
from mewcode.providers.base import (
    Done,
    Message,
    Provider,
    ReminderBlock,
    TextBlock,
    TextDelta,
    ToolCallDone,
    ToolResultBlock,
    ToolUseBlock,
)

if TYPE_CHECKING:
    from mewcode.compaction.estimate import TokenEstimator
    from mewcode.conversation import Conversation
    from mewcode.context.runtime import StateTracker

TAIL_MIN_MSGS = 5
TAIL_TOKENS = 10_000       # est token
RENDER_CAP = 150_000       # 渲染给摘要模型的文本上限（字符）
RENDER_FILE_CAP = 15_000   # 恢复文件单文件上限（字符 ≈5K tok）
AUTO_MARGIN = 13_000
MANUAL_MARGIN = 3_000
BREAKER_LIMIT = 3
RECENT_FILES_MAX = 5
HYSTERESIS_NEW_MSGS = 5    # 距上次压缩新增 <N 条且仍超 → 迟滞跳过

LEGACY_SUMMARY_SYSTEM = """你是对话压缩器。你的输出只用于给 AI 编程助手恢复上下文。禁止调用任何工具，只输出一个 JSON 对象，不输出 analysis 或 Markdown。

JSON 固定结构：
{"summary":"背景、决策、发现、已完成和未完成事项","contract_changes":[],"state_changes":{}}

只追加示例：新要求不冲突时使用 add，不填 target_id，旧要求继续有效：
{"summary":"新增回归测试要求","contract_changes":[{"source_id":"msg-add","changes":[{"operation":"add","kind":"acceptance","text":"为登录接口补充回归测试。","source_quote":"为登录接口补充回归测试。"}]}],"state_changes":{}}

替代示例：用户明确修改已有要求时使用 replace，必须填写有效旧要求 ID，旧记录保留为 superseded：
{"summary":"修改允许范围","contract_changes":[{"source_id":"msg-replace","changes":[{"operation":"replace","target_id":"req-scope","kind":"scope","text":"只允许修改 src/auth/ 和 tests/auth/。","source_quote":"只允许修改 src/auth/ 和 tests/auth/。"}]}],"state_changes":{}}

contract_changes 为 []、state_changes 为 {} 表示本次没有变更，不表示清空已有记录。source_id、target_id、时间、版本、证据和用户身份不得虚构；只处理本次将被压缩的消息，不使用保留尾部的新消息。"""

SUMMARY_SYSTEM = """你是对话压缩器，负责为编程助手恢复上下文。
必须在同一次响应中同时提交 update_contract 和 update_state 两个独立的工具调用（parallel tool calls），各一次；没有变更也必须调用。这两个提交相互独立，不要先调用一个再等待工具结果，运行时不会提供第二轮摘要请求。只提交一个工具视为整次摘要失败。不要输出正文、Markdown 或自由 JSON，不要调用其他工具。两个工具的参数 schema 是唯一字段规范，禁止自创字段或枚举值。

update_contract 的 contract_changes 按原始 source_id 分组；只使用给出的 message_id。kind 只能是 goal、scope、prohibition、acceptance，禁止使用 behavior、workflow 等自创类型。
只追加示例：调用 update_contract，参数为 {"contract_changes":[{"source_id":"msg-add","changes":[{"operation":"add","kind":"scope","text":"只允许修改 src/auth/。","source_quote":"只允许修改 src/auth/。"}]}]}。不填 target_id，其他旧要求继续有效。
替代示例：用户明确修改旧要求时，调用 update_contract，参数为 {"contract_changes":[{"source_id":"msg-replace","changes":[{"operation":"replace","target_id":"req-scope","kind":"scope","text":"只允许修改 src/auth/ 和 tests/auth/。","source_quote":"只允许修改 src/auth/ 和 tests/auth/。"}]}]}。target_id 必须来自已知快照；替代旧条目，不清空无关要求。
没有合同变更时仍调用 update_contract，参数为 {"contract_changes":[]}。

调用 update_state 时，把背景、决策、发现、已完成和未完成事项写入 summary；state_changes 只提交 schema 允许的字段，不要自创 diagnostics、implementation 等字段。
状态示例：{"summary":"已读取配置，尚未修改；下一步修复登录。","state_changes":{"phase":"实现中","next_action":"修复登录"}}。
没有状态变更时仍调用 update_state，参数为 {"summary":"本次摘要正文","state_changes":{}}。
items 按 ID 合并；没有可靠事项或证据 ID 时不填写，不能凭总结标为 verified。只引用本次压缩范围内已知的证据。

两个工具提交的都是候选，运行时统一校验后才应用。空变更不表示清空记录。source_quote 必须是对应原始消息中的原文；不得虚构 source_id、target_id、证据、用户身份、时间或版本。只整理本次提供的将被压缩消息，不推测保留尾部的新要求。"""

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


def _tool_result_keys(messages: list[Message]) -> set[str]:
    """返回统一证据 ID 或旧消息调用 ID，用于清理冻结账本。"""
    return {
        b.evidence_id or b.tool_use_id
        for m in messages
        if isinstance(m.content, list)
        for b in m.content
        if isinstance(b, ToolResultBlock)
    }


def _context_snapshots(messages: list[Message]) -> list[str]:
    """提取旧摘要中的快照，snip 降级时继续保留可追溯边界。"""
    return [
        block.text
        for message in messages
        if isinstance(message.content, list)
        for block in message.content
        if isinstance(block, ReminderBlock)
        and "<context-snapshot" in block.text
    ]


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


def render_for_summary(
    messages: list[Message], marked_ids: set[str], *, cap: int | None = RENDER_CAP,
) -> str:
    """旧段文本化喂摘要模型；已存盘块加标记让摘要收录文件路径。"""
    lines: list[str] = []
    for index, m in enumerate(messages):
        prefix = f"[message_id={m.message_id or f'msg-{index}'}] "
        content = m.content
        if isinstance(content, str):
            lines.append(f"{prefix}{m.role}: {content}")
            continue
        for b in content:
            if isinstance(b, TextBlock):
                lines.append(f"{prefix}{m.role}: {b.text}")
            elif isinstance(b, ReminderBlock):
                lines.append(f"{prefix}已有摘要边界: {b.text}")
            elif isinstance(b, ToolUseBlock):
                lines.append(
                    f"{prefix}{m.role} 调用工具 {b.name}: "
                    f"{str(b.input)[:300]}"
                )
            elif isinstance(b, ToolResultBlock):
                body = b.content
                key = b.evidence_id or b.tool_use_id
                if key in marked_ids:
                    if b.evidence_id:
                        body = (
                            f"[注：该结果全文证据 ID 为 {b.evidence_id}，"
                            "可调用 read_evidence 分段读取]\n" + body
                        )
                    else:
                        body = (
                            "[注：该结果全文已存盘至 "
                            f".mewcode/tool-results/"
                            f"{_SAFE_ID.sub('_', b.tool_use_id)}.txt]\n{body}"
                        )
                lines.append(f"{prefix}工具结果: {body[:800]}")
    text = "\n".join(lines)
    if cap is not None and len(text) > cap:
        half = cap // 2
        cut = len(text) - cap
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


def _summary_sources(messages: list[Message]) -> dict[str, tuple[str, str]]:
    """为摘要范围建立稳定的来源映射；只绑定可见的 user 原文。"""
    sources: dict[str, tuple[str, str]] = {}
    for index, message in enumerate(messages):
        if message.role != "user":
            continue
        if isinstance(message.content, str):
            text = message.content
        else:
            parts = [
                block.text for block in message.content
                if isinstance(block, TextBlock)
            ]
            text = "\n".join(parts)
        if text.strip():
            sources[message.message_id or f"msg-{index}"] = ("user", text)
    return sources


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
        self.last_candidate: SummaryCandidate | None = None
        self.last_render_complete = True
        self.warnings: list[str] = []
        self.usage: dict[str, int] = {"input": 0, "output": 0, "cache_read": 0}

    async def compact(
        self,
        conv: "Conversation",
        provider: Provider,
        offloader: Offloader,
        estimator: "TokenEstimator",
        *,
        manual: bool = False,
        tracker: "StateTracker | None" = None,
    ) -> str | None:
        """返回 "summary" | "snip" | "skip"(迟滞) | None(无可压)。"""
        self.warnings = []
        messages = conv.messages
        i = split_point(messages)
        if i <= 0:
            return None
        old = deepcopy(messages[:i])
        version = tracker.summary_version() if tracker else None

        def is_current() -> bool:
            current = conv.messages[:i]
            return current == old and [
                m.message_id for m in current
            ] == [m.message_id for m in old]

        if self.breaker_open and not manual:
            return self._snip(conv, old, offloader, estimator)
        if not manual and self._hysteresis(len(messages)):
            return "skip"

        summary = await self._llm_summary(
            old, provider, offloader, structured=tracker is not None,
        )
        if (not is_current() or tracker is not None
                and tracker.summary_version() != version):
            self.warnings.append("摘要期间输入或任务语义已变化，已保留原历史")
            return "skip"
        if not self.last_render_complete:
            self.warnings.append("摘要输入发生截断，未发布完整快照，已保留用户原文")
            return self._snip(conv, old, offloader, estimator)
        if summary is None:
            self.failures += 1
            if self.failures >= BREAKER_LIMIT:
                self.breaker_open = True
            return self._snip(conv, old, offloader, estimator)

        self.failures = 0
        self.breaker_open = False

        installed: Message | None = None

        def publish(snapshot_xml: str | None, *, invalid: bool = False) -> None:
            nonlocal installed
            boundary = (
                "对话已被压缩。以下是早前对话的摘要（供继续工作参考）：\n\n"
                f"{summary}\n\n——压缩边界——\n"
                "需要文件细节请用 read_file 重新读取，勿凭摘要脑补代码。"
            )
            if snapshot_xml is not None:
                boundary += "\n\n" + snapshot_xml
            if invalid:
                boundary += (
                    "\n\n候选未通过来源或版本校验，以下用户要求仍需核验：\n"
                    + "\n".join(
                        f"- {text}" for _, text in _summary_sources(old).values()
                    )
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
            installed = Message("user", [ReminderBlock(boundary)])
            new_msgs = [installed]
            files_msg = self._files_message(recent_read_files(old))
            if files_msg is not None:
                new_msgs.append(files_msg)
            conv.replace_range(0, i, new_msgs)
            offloader.forget(_tool_result_keys(old))
            estimator.reset_anchor()
            self.last_compact_len = len(conv.messages)

        if tracker is not None and self.last_candidate is not None:
            try:
                warning = await tracker.apply_summary_candidate(
                    self.last_candidate,
                    sources=_summary_sources(old),
                    boundary={
                        "through_message": old[-1].message_id,
                        "coverage": "complete",
                    },
                    cwd=self._cwd,
                    evidence_ids={
                        b.evidence_id for m in old
                        if isinstance(m.content, list) for b in m.content
                        if isinstance(b, ToolResultBlock) and b.evidence_id
                    },
                    expected_version=version, is_current=is_current,
                    publish=publish,
                )
                if warning:
                    self.warnings.append(warning)
                    if installed is not None:
                        installed.content[0].text += "\n\n" + warning
                        if conv.messages and conv.messages[0] is installed:
                            conv.replace_range(0, 1, [installed])
            except ValueError:
                if (not is_current()
                        or tracker.summary_version() != version):
                    self.warnings.append("摘要提交冲突，已保留原历史")
                    return "skip"
                # 非法候选不改变合同、状态或边界；保留旧快照和用户原文。
                previous = _context_snapshots(old)
                publish("\n\n".join(previous) if previous else None, invalid=True)
        else:
            previous = _context_snapshots(old)
            publish("\n\n".join(previous) if previous else None)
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
        *, structured: bool = False,
    ) -> str | None:
        marked = set(offloader.state.replacements)
        full_render = render_for_summary(old, marked, cap=None)
        self.last_render_complete = len(full_render) <= RENDER_CAP
        rendered = (full_render if self.last_render_complete
                    else render_for_summary(old, marked))
        prompt = Message(
            "user",
            "以下是早前对话的原文记录，请按系统提示要求压缩：\n\n" + rendered,
        )
        chunks: list[str] = []
        calls: list[ToolCallDone] = []
        self.last_candidate = None
        done = False
        try:
            async for ev in provider.stream(
                [prompt],
                system=SUMMARY_SYSTEM if structured else LEGACY_SUMMARY_SYSTEM,
                tools=summary_tools() if structured else [],
            ):
                if isinstance(ev, TextDelta):
                    chunks.append(ev.text)
                elif isinstance(ev, ToolCallDone):
                    calls.append(ev)
                elif isinstance(ev, Done):
                    done = True
                    counts = ev.usage or {}
                    for target, key in (
                        ("input", "input_tokens"), ("output", "output_tokens"),
                        ("cache_read", "cache_read_input_tokens"),
                    ):
                        self.usage[target] += int(counts.get(key) or 0)
                    break
        except (ProviderError, OSError):
            return None
        if structured:
            if not done:
                return None
            try:
                self.last_candidate = parse_tool_candidates(calls)
            except ValueError:
                return None
            return self.last_candidate.summary
        raw = "".join(chunks)
        try:
            self.last_candidate = parse_summary_output(raw)
            return self.last_candidate.summary
        except ValueError:
            # 旧 provider/旧会话仍支持原有 <summary> 响应格式。
            self.last_candidate = None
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
        snapshots = _context_snapshots(old)
        snapshot_note = (
            "\n\n" + "\n\n".join(snapshots) if snapshots else ""
        )
        sources = [text for _, text in _summary_sources(old).values()]
        source_note = (
            "\n\n未生成摘要，以下用户原文要求仍需核验：\n"
            + "\n".join(f"- {text}" for text in sources)
            if sources else ""
        )
        note = Message(
            "user",
            [
                ReminderBlock(
                    f"早前 {len(old)} 条消息因上下文不足被直接移除"
                    "（未生成摘要）。需要早前信息请坦白告知用户已丢失，"
                    "或重新读取相关文件。" + snapshot_note + source_note
                )
            ],
        )
        conv.replace_range(0, len(old), [note])
        offloader.forget(_tool_result_keys(old))
        estimator.reset_anchor()
        return "snip"
