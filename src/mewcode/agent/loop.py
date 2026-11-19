"""AgentLoop：ReAct 循环。

stream → 收集调用 → 分批执行 → 结果回灌 → 再 stream，
直到模型不再要工具或触发停止条件。最后一个事件必为 AgentDone。
"""

from __future__ import annotations

import asyncio
import logging
from html import escape
from typing import TYPE_CHECKING, AsyncIterator, Callable

from mewcode.agent.collector import StreamCollector
from mewcode.agent.events import (
    AgentDone,
    AgentError,
    AgentEvent,
    Compacted,
    RoundStart,
    StateWarning,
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
    from mewcode.context.runtime import StateTracker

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
    return msgs[:-1] + [Message("user", content, last.message_id)]


def _evidence_notice(
    content: str, evidence_id: str, tool_name: str, call_id: str,
) -> str:
    """在工具结果预览中标明完整证据 ID 及对应调用来源。"""
    return (
        f'{content}\n<evidence id="{escape(evidence_id, quote=True)}" '
        f'tool="{escape(tool_name, quote=True)}" '
        f'call-id="{escape(call_id, quote=True)}">'
        "原始结果已保存，可调用 read_evidence 分段读取"
        "</evidence>"
    )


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
        state_tracker: "StateTracker | None" = None,
        tools_factory: Callable[[], list[ToolSpec]] | None = None,
    ) -> None:
        self._provider = provider
        self._reg = registry
        self._ctx = ctx
        self.max_iterations = max_iterations
        self.unknown_tool_limit = unknown_tool_limit
        self._reminder = reminder
        self._compactor = compactor
        self._state_tracker = state_tracker
        self._tools_factory = tools_factory

    async def run(
        self,
        conv: Conversation,
        *,
        system: "str | list[SystemBlock]",
        tools: list[ToolSpec],
    ) -> AsyncIterator[AgentEvent]:
        finished = False
        try:
            async for event in self._run(conv, system=system, tools=tools):
                warning = await self._observe_state(event)
                if warning is not None:
                    yield warning
                if isinstance(event, AgentDone):
                    finished = True
                    warning = await self._checkpoint_environment(conv)
                    if warning is not None:
                        yield warning
                yield event
        except asyncio.CancelledError:
            warning = await self._observe_state(AgentDone("cancelled"))
            if warning is not None:
                yield warning
            finished = True
            warning = await self._checkpoint_environment(conv)
            if warning is not None:
                yield warning
            yield AgentDone("cancelled")
        except Exception as exc:
            await self._observe_state(AgentError(str(exc)))
            await self._observe_state(AgentDone("error"))
            finished = True
            await self._checkpoint_environment(conv)
            raise
        finally:
            if not finished:
                # 消费方主动关闭生成器时也保存中断态；此处不能再 yield。
                await self._observe_state(AgentDone("cancelled"))
                await self._checkpoint_environment(conv)

    async def _checkpoint_environment(self, conv) -> StateWarning | None:
        from mewcode.context.recovery import checkpoint_environment
        from mewcode.memory.session import SessionStore

        if not isinstance(conv.listener, SessionStore):
            return None
        try:
            await checkpoint_environment(
                conv.listener, self._ctx.cwd, self._state_tracker,
            )
        except Exception as exc:
            message = f"环境基准保存失败：{exc}"
            logging.getLogger(__name__).warning(message)
            return StateWarning(message)
        return None

    async def _observe_state(self, event) -> StateWarning | None:
        if self._state_tracker is None:
            return None
        try:
            await self._state_tracker.observe(event, self._ctx.cwd)
        except Exception as exc:
            message = f"工作状态或证据保存失败：{exc}"
            logging.getLogger(__name__).warning(message)
            return StateWarning(message)
        return None

    async def _run(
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

            # 可选刷新工具视图；默认保留调用方提供的固定清单。
            if self._tools_factory is not None:
                tools = self._tools_factory()

            # 一轮只收集一次临时 reminder；压缩预算和重试复用同一文本。
            rtext = (
                self._reminder.reminder_for(n) if self._reminder else None
            )

            # ---- 压缩：轻层视图 → 必要时重层（先轻后重）----
            msgs = conv.messages
            if self._compactor:
                msgs, cevs = await self._compactor.before_request(
                    conv, self._provider, system=system, tools=tools,
                    reminder=rtext, tracker=self._state_tracker,
                )
                for ce in cevs:
                    yield ce
                if any(isinstance(ce, Compacted) and ce.kind == "blocked"
                       for ce in cevs):
                    yield AgentError(cevs[-1].detail)
                    yield AgentDone("error")
                    return
            usage_view = msgs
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
                            conv, self._provider, manual=True, system=system,
                            tools=tools, reminder=rtext,
                            tracker=self._state_tracker,
                        )
                        for ce in cevs:
                            yield ce
                        if any(isinstance(ce, Compacted) and ce.kind == "blocked"
                               for ce in cevs):
                            yield AgentError(cevs[-1].detail)
                            yield AgentDone("error")
                            return
                        usage_view = msgs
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
                # 锚定实际发送的裁剪视图；临时 reminder 单独计入指纹。
                self._compactor.observe_usage(
                    collector.usage, len(usage_view),
                    messages=usage_view,
                    system=system, tools=tools, reminder=rtext,
                )

            conv.add_assistant(collector.text, collector.calls)
            if not collector.calls:
                yield AgentDone("completed")
                return

            # ---- 工具执行（分批：只读并发段 / 非只读串行）----
            results: dict[str, list[ToolResult]] = {}
            interrupted = False
            try:
                async for out in self._execute(collector.calls):
                    yield out
                    if isinstance(out, ToolCallEnd):
                        results.setdefault(out.id, []).append(out.result)
            except asyncio.CancelledError:
                interrupted = True

            # 按调用序写结果；未执行的补"被用户中断"（历史无悬空 tool_use）
            blocks = []
            for call in collector.calls:
                queue = results.get(call.id)
                if queue:
                    blocks.append(self._result_block(call, queue.pop(0)))
                else:
                    blocks.append(
                        ToolResultBlock(call.id, _INTERRUPTED, is_error=True)
                    )
            conv.add_tool_results(blocks)
            if interrupted:
                yield AgentDone("cancelled")
                return

            # ---- 未知工具连击防线 ----
            if all(
                b.is_error and b.content.startswith(_UNKNOWN_PREFIX)
                for b in blocks
            ):
                unknown_streak += 1
            else:
                unknown_streak = 0
            if unknown_streak >= self.unknown_tool_limit:
                yield AgentDone("unknown_tool")
                return

        yield AgentDone("max_iterations")

    def _result_block(self, call, result: ToolResult) -> ToolResultBlock:
        """把运行时保存的证据引用绑定到具体工具结果消息。"""
        ref = (
            self._state_tracker.take_evidence(call.id)
            if self._state_tracker is not None else None
        )
        evidence_id = ref.id if ref is not None else None
        content = result.content
        if evidence_id is not None:
            content = _evidence_notice(content, evidence_id, call.name, call.id)
        return ToolResultBlock(
            call.id, content, result.is_error, evidence_id=evidence_id,
        )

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
                    *(self._reg.execute(
                        self._ctx, c.name, c.input or {},
                        preserve_raw=self._state_tracker is not None,
                        call_id=c.id,
                    ) for c in seg)
                )
                for c, r in zip(seg, rs):
                    yield ToolCallEnd(c.id, c.name, r)
                i = j
            else:
                c = calls[i]
                yield ToolCallStart(c.id, c.name, c.input)
                r = await self._reg.execute(
                    self._ctx, c.name, c.input or {},
                    preserve_raw=self._state_tracker is not None,
                    call_id=c.id,
                )
                yield ToolCallEnd(c.id, c.name, r)
                i += 1
