"""AgentLoop：ReAct 循环。

stream → 收集调用 → 分批执行 → 结果回灌 → 再 stream，
直到模型不再要工具或触发停止条件。最后一个事件必为 AgentDone。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, AsyncIterator

from mewcode.agent.collector import StreamCollector
from mewcode.agent.events import (
    AgentDone,
    AgentError,
    AgentEvent,
    Compacted,
    RoundStart,
    ToolCallEnd,
    ToolCallStart,
)
from mewcode.conversation import Conversation
from mewcode.errors import ProviderError
from mewcode.providers.base import (
    Message,
    Provider,
    ReminderBlock,
    SystemBlock,
    TextBlock,
    ToolResultBlock,
    ToolSpec,
)
from mewcode.sysprompt.reminders import ReminderPolicy
from mewcode.tools.base import ToolContext, ToolResult
from mewcode.tools.registry import ToolRegistry

if TYPE_CHECKING:
    from mewcode.compaction import Compactor

# 执行被取消时补进历史的中断结果（保证悬空 tool_use 都有 tool_result）
_INTERRUPTED = "（执行被用户中断）"
_UNKNOWN_PREFIX = "未知工具"


def _with_reminder(msgs: list[Message], text: str) -> list[Message]:
    """把 reminder 拼进末条 user 消息尾部（副本，不改 conv 原件）。

    循环语义保证末条消息必为 user（提问或 tool_results）。
    """
    last = msgs[-1]
    content = (
        list(last.content)
        if isinstance(last.content, list)
        else [TextBlock(last.content)]
    )
    content.append(ReminderBlock(text))
    return msgs[:-1] + [Message("user", content)]


class AgentLoop:
    def __init__(
        self,
        provider: Provider,
        registry: ToolRegistry,
        ctx: ToolContext,
        *,
        max_iterations: int = 30,
        unknown_tool_limit: int = 2,
        reminder: ReminderPolicy | None = None,
        compactor: "Compactor | None" = None,
    ) -> None:
        self._provider = provider
        self._reg = registry
        self._ctx = ctx
        self.max_iterations = max_iterations
        self.unknown_tool_limit = unknown_tool_limit
        self._reminder = reminder
        self._compactor = compactor

    async def run(
        self,
        conv: Conversation,
        *,
        system: "str | list[SystemBlock]",
        tools: list[ToolSpec],
    ) -> AsyncIterator[AgentEvent]:
        # 惰性导入：loop ← compaction ← agent.events 存在包级循环，运行时解
        from mewcode.compaction import is_overflow_error

        unknown_streak = 0
        for n in range(1, self.max_iterations + 1):
            yield RoundStart(n)

            # ---- 压缩：轻层视图 → 必要时重层（先轻后重）----
            msgs = conv.messages
            if self._compactor:
                msgs, cevs = await self._compactor.before_request(
                    conv, self._provider
                )
                for ce in cevs:
                    yield ce
            rtext = (
                self._reminder.reminder_for(n) if self._reminder else None
            )
            if rtext:
                msgs = _with_reminder(msgs, rtext)

            # ---- 一轮 LLM 流式响应（overflow → 强制压缩重试一次）----
            retried = False
            while True:
                collector = StreamCollector()
                try:
                    async for ev in self._provider.stream(
                        msgs, system=system, tools=tools
                    ):
                        if out := collector.feed(ev):
                            yield out
                    break
                except ProviderError as e:
                    if (
                        self._compactor
                        and not retried
                        and is_overflow_error(e)
                    ):
                        retried = True
                        yield Compacted(
                            "retry", "上下文超限，强制压缩后重试"
                        )
                        msgs, cevs = await self._compactor.before_request(
                            conv, self._provider, manual=True
                        )
                        for ce in cevs:
                            yield ce
                        if rtext:
                            msgs = _with_reminder(msgs, rtext)
                        continue
                    yield AgentError(str(e))
                    yield AgentDone("error")
                    return
                except asyncio.CancelledError:
                    yield AgentDone("cancelled")
                    return

            if not collector.done:
                yield AgentError("流未正常结束（未收到 Done）")
                yield AgentDone("error")
                return

            if self._compactor and collector.usage:
                # 锚点按"发送时 conv 条数"计（reminder 视图与 conv 同长）
                self._compactor.observe_usage(
                    collector.usage, len(conv.messages)
                )

            conv.add_assistant(collector.text, collector.calls)
            if not collector.calls:
                yield AgentDone("completed")
                return

            # ---- 工具执行（分批：只读并发段 / 非只读串行）----
            results: dict[str, ToolResult] = {}
            interrupted = False
            try:
                async for out in self._execute(collector.calls):
                    yield out
                    if isinstance(out, ToolCallEnd):
                        results[out.id] = out.result
            except asyncio.CancelledError:
                interrupted = True

            # 按调用序写结果；未执行的补"被用户中断"（历史无悬空 tool_use）
            blocks = [
                (
                    ToolResultBlock(
                        c.id, results[c.id].content, results[c.id].is_error
                    )
                    if c.id in results
                    else ToolResultBlock(c.id, _INTERRUPTED, is_error=True)
                )
                for c in collector.calls
            ]
            conv.add_tool_results(blocks)
            if interrupted:
                yield AgentDone("cancelled")
                return

            # ---- 未知工具连击防线 ----
            if all(b.is_error and b.content.startswith(_UNKNOWN_PREFIX) for b in blocks):
                unknown_streak += 1
            else:
                unknown_streak = 0
            if unknown_streak >= self.unknown_tool_limit:
                yield AgentDone("unknown_tool")
                return

        yield AgentDone("max_iterations")

    async def _execute(self, calls) -> AsyncIterator[AgentEvent]:
        """按调用序分批执行：连续 read_only 段 gather，非只读串行。

        is_read_only 对未知工具返回 False，未知名自动归入串行段，
        registry.execute 统一回灌"未知工具"错误。
        """
        n, i = len(calls), 0
        while i < n:
            if self._reg.is_read_only(calls[i].name):
                # 收集连续只读段
                j = i
                while j < n and self._reg.is_read_only(calls[j].name):
                    j += 1
                seg = calls[i:j]
                for c in seg:
                    yield ToolCallStart(c.id, c.name, c.input)
                rs = await asyncio.gather(
                    *(self._reg.execute(self._ctx, c.name, c.input or {}) for c in seg)
                )
                for c, r in zip(seg, rs):
                    yield ToolCallEnd(c.id, c.name, r)
                i = j
            else:
                c = calls[i]
                yield ToolCallStart(c.id, c.name, c.input)
                r = await self._reg.execute(self._ctx, c.name, c.input or {})
                yield ToolCallEnd(c.id, c.name, r)
                i += 1
