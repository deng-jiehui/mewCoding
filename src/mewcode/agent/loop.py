"""AgentLoop：ReAct 循环。

stream → 收集调用 → 分批执行 → 结果回灌 → 再 stream，
直到模型不再要工具或触发停止条件。最后一个事件必为 AgentDone。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from mewcode.agent.collector import StreamCollector
from mewcode.agent.events import (
    AgentDone,
    AgentError,
    AgentEvent,
    Compacted,
    CoordinationOut,
    RoundStart,
    StopReason,
    TextOut,
    ToolCallEnd,
    ToolCallStart,
    VerificationOut,
)
from mewcode.agent.progress import (
    TurnProgress,
    claims_change,
    claims_tests_passed,
    requested_baseline,
    with_note,
)
from mewcode.conversation import Conversation
from mewcode.delegation import requested_line_edit
from mewcode.errors import ProviderError
from mewcode.providers.base import (
    TRUNCATED_STOP_REASONS,
    ActionTools,
    Message,
    Provider,
    SystemBlock,
    ToolResultBlock,
    ToolSpec,
)
from mewcode.runtime import RunContext
from mewcode.sysprompt.reminders import ReminderPolicy
from mewcode.tools.base import ToolContext, ToolResult
from mewcode.tools.definitions import DefinitionEdit
from mewcode.tools.file_tools import EditFileTool, ReadFileTool
from mewcode.tools.registry import ToolRegistry
from mewcode.turn import TurnState

if TYPE_CHECKING:
    from mewcode.compaction import Compactor
    from mewcode.evolution.adaptation import LearningTurn
    from mewcode.subagent.coordination import Collaboration

# 执行被取消时补进历史的中断结果（保证悬空 tool_use 都有 tool_result）
_INTERRUPTED = "（执行被用户中断）"
_UNKNOWN_PREFIX = "未知工具"


def _with_reminder(msgs: list[Message], text: str) -> list[Message]:
    """把 reminder 拼进末条 user 消息尾部（副本，不改 conv 原件）。

    循环语义保证末条消息必为 user（提问或 tool_results）。
    """
    return msgs[:-1] + [with_note(msgs[-1], text)]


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
        compactor: Compactor | None = None,
        verification_commands: tuple[str, ...] = (),
        verification_trusted: bool = True,
        collaboration: Collaboration | None = None,
        learning: LearningTurn | None = None,
    ) -> None:
        self._provider = provider
        self._reg = registry
        self._ctx = ctx
        self.max_iterations = max_iterations
        self.unknown_tool_limit = unknown_tool_limit
        self._reminder = reminder
        self._compactor = compactor
        self._verification_commands = verification_commands
        self._verification_trusted = verification_trusted
        self._team = None if ctx.subagent_kind else collaboration
        self._learning = None if ctx.subagent_kind else learning

    async def run(
        self,
        conv: Conversation,
        *,
        system: str | list[SystemBlock],
        tools: list[ToolSpec],
    ) -> AsyncIterator[AgentEvent]:
        if self._ctx.turn is None and not self._ctx.subagent_kind:
            self._ctx.turn = TurnState()
        if self._learning:
            self._learning.previous = conv.last_learning_event
        conv.last_learning_event = self._ctx.turn.id if self._learning else ""
        run = self._ctx.run = RunContext(self._ctx.session, self._ctx.cwd)
        await run.start()
        reason: StopReason = "cancelled"
        try:
            if self._team:
                if self._learning:
                    await self._learning.refresh()
                plan = await self._team.plan(
                    self._provider, self._reg, self._ctx, tools,
                    prefer_solo=bool(self._learning and self._learning.prefer_solo),
                )
                if inputs := self._team.complete_inputs:
                    yield CoordinationOut(
                        "主任务预读 · " + "、".join(item["path"] for item in inputs)
                    )
                if plan.block_delegation:
                    tools = [t for t in tools if t.name not in {"agent", "send_message"}]
                if plan.mode == "parallel":
                    yield CoordinationOut(f"并行调查 · {plan.reason}")
                    await self._team.investigate()
                    yield CoordinationOut(self._team.summary())
            async with aclosing(self._run_steps(conv, system=system, tools=tools)) as steps:
                async for event in steps:
                    if isinstance(event, AgentDone):
                        reason = event.reason
                        break
                    yield event
        except asyncio.CancelledError:
            reason = "cancelled"
        except Exception:
            reason = "error"
            raise
        finally:
            await run.finish(reason)
        if self._learning and not self._ctx.allow_read_only:
            await self._learning.finish(self._ctx.turn, reason)
            if self._learning.error:
                yield CoordinationOut(self._learning.error)
        # 终态发布前完成回收，即使调用方收到 AgentDone 就停止迭代。
        yield AgentDone(reason)

    async def _restore_read(self, args: dict) -> str | None:
        # 恢复片段仍要通过本轮权限、白名单与钩子，不能为行编辑创建新的直接读取凭证。
        if type(self._reg.get("read_file")) is not ReadFileTool:
            return None
        ctx = replace(self._ctx, allow_read_only=True, read_spans={})
        result = await self._reg.execute(ctx, "read_file", args)
        return None if result.is_error else result.content

    async def _context_view(self, conv, tools, *, manual=False):
        from mewcode.compaction import Compactor

        options = {"manual": True} if manual else {}
        if isinstance(self._compactor, Compactor):
            if manual:
                options["overflow"] = True
            elif any(t.name == "read_file" for t in tools):
                options["restore"] = self._restore_read
        return await self._compactor.before_request(conv, self._provider, **options)

    def _action_tools(self, tools, progress, editing, remaining):
        if not editing or getattr(self._provider, "local_actions", False) is not True:
            return tools
        choose = progress.needs_action(
            editing, remaining,
            repairing=self._team.repairing and not self._team.repaired,
        )
        if not choose and not self._ctx.read_spans:
            return tools
        editor = self._reg.get("edit_file")
        focused = None
        if type(editor) is EditFileTool and editor.spec() in tools:
            focused = editor.action_spec(
                self._ctx, prefer_lines=requested_line_edit(self._team.prompt),
                # 多文件连续修改时，先前的定义标签容易在写入后失效。
                # 保持路径和行号格式，与历史中真正执行的请求一致。
                allow_definition=not progress.invalid_target and not (
                    self._verification_trusted and self._verification_commands
                    and len(self._team.complete_inputs) > 1
                ),
            )
        # 行号必填与要求模型做出明确选择是两件事。编辑失败后仍可主动说明障碍。
        return ActionTools(tools, focused=focused, require_choice=choose)

    async def _refresh_for_repair(self, progress, anchor, *, stale_path="") -> bool:
        if (
            not self._team or not progress.inputs_visible
            or not self._verification_trusted or not self._verification_commands
            or getattr(self._provider, "local_actions", False) is not True
        ):
            return False
        remaining = self._team.remaining_requests()
        if remaining is not None and remaining < 2:
            return False
        before = dict(self._ctx.read_spans)
        if not (note := await self._team.repair_context(stale_path=stale_path)):
            return False
        # 补读和对应行号必须随该次回执一起被压缩或撤回，不能写入长期会话。
        progress.bind_reads(self._ctx, before, anchor)
        progress.notes.append((anchor, note))
        return True

    @staticmethod
    def _action_reminder(reminder, progress, tools, editing, remaining):
        hint = progress.hint(
            editing, remaining,
            by_definition=isinstance(tools, ActionTools)
            and isinstance(tools.focused, DefinitionEdit),
        )
        return "\n\n".join(filter(None, (reminder, hint)))

    async def _run_steps(
        self, conv: Conversation, *, system: str | list[SystemBlock], tools: list[ToolSpec],
    ) -> AsyncIterator[AgentEvent]:
        # 惰性导入：loop ← compaction ← agent.events 存在包级循环，运行时解
        from mewcode.compaction import is_overflow_error

        turn = self._ctx.turn
        owns_turn = turn is not None and not self._ctx.subagent_kind
        progress = TurnProgress()
        retried_short = False
        last_line_edit = ""
        if self._team and owns_turn and conv.messages and self._team.complete_inputs:
            progress.attach_reads(conv.messages[-1], self._team.complete_inputs, self._ctx)
            progress.offer_baseline = (
                self._verification_trusted
                and any(t.name == "run_command" for t in tools)
                and (self._ctx.allowed_tools is None or "run_command" in self._ctx.allowed_tools)
                and requested_baseline(self._team.prompt, self._verification_commands)
            )
        unknown_streak = 0
        for n in range(1, self.max_iterations + 1):
            yield RoundStart(n)

            # ---- 压缩：轻层视图 → 必要时重层（先轻后重）----
            msgs = conv.messages
            if self._compactor:
                msgs, cevs = await self._context_view(conv, tools)
                progress.revoke_hidden(self._ctx, msgs)
                for ce in cevs:
                    yield ce
            rtext = (
                self._reminder.reminder_for(n) if self._reminder else None
            )
            if self._learning:
                await self._learning.refresh()
                # 先完成实际工作，再强调汇报格式，避免小模型在编辑阶段转去撰写总结。
                reporting = owns_turn and progress.command_succeeded and turn.changed_workspaces()
                note = self._learning.reminder() if reporting else self._learning.feedback
                rtext = "\n\n".join(filter(None, (rtext, note)))
            round_tools = tools
            editing = False
            if self._team and self._team.tracks_progress:
                msgs = progress.view(msgs, self._team.feedback)
                if n == 1 and self._learning and progress.inputs_visible:
                    self._learning.record_preload()
                self._team.feedback = ""
                round_tools = [t for t in tools if t.name not in progress.repeated]
                editing = (
                    self._team.work_mode == "edit"
                    and not self._ctx.allow_read_only
                    and any(t.name in {"edit_file", "write_file"} for t in round_tools)
                )
                remaining = self.max_iterations - n + 1
                if (capacity := self._team.remaining_requests()) is not None:
                    remaining = min(remaining, capacity)
                allowed = round_tools
                round_tools = self._action_tools(allowed, progress, editing, remaining)
                previous_reminder = rtext
                rtext = self._action_reminder(
                    previous_reminder, progress, round_tools, editing, remaining
                )
            if rtext:
                msgs = _with_reminder(msgs, rtext)

            # 实施任务统一等待可信验收，单文件修改也不能提前宣布测试通过。
            hold = bool(
                self._team and (turn.coordination.mode == "parallel" or editing)
                and turn.changed_workspaces() and self._verification_commands
                and self._verification_trusted and not self._ctx.allow_read_only
            )
            # 无写入时也暂存实施结论，避免错误的“已修改”先流入终端和会话。
            verify_claim = editing and owns_turn and not turn.changed_workspaces()
            verify_pass = editing and owns_turn and not hold and not progress.command_succeeded
            buffered = hold or verify_claim or verify_pass
            # ---- 一轮 LLM 流式响应（overflow → 强制压缩重试一次）----
            retried = False
            while True:
                collector = StreamCollector()
                try:
                    stream = self._provider.stream(msgs, system=system, tools=round_tools)
                    async with aclosing(stream):
                        async for ev in stream:
                            if (out := collector.feed(ev)) and (
                                not buffered or not isinstance(out, TextOut)
                            ):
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
                        msgs, cevs = await self._context_view(conv, tools, manual=True)
                        progress.revoke_hidden(self._ctx, msgs)
                        for ce in cevs:
                            yield ce
                        if self._team and self._team.tracks_progress:
                            msgs = progress.view(msgs, "")
                            if (capacity := self._team.remaining_requests()) is not None:
                                remaining = min(remaining, capacity)
                            round_tools = self._action_tools(allowed, progress, editing, remaining)
                            rtext = self._action_reminder(
                                previous_reminder, progress, round_tools, editing, remaining
                            )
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

            by_definition = isinstance(round_tools, ActionTools) and isinstance(
                round_tools.focused, DefinitionEdit
            )
            syntax_guard = None
            if by_definition:
                collector.calls = [round_tools.focused.expand(c) for c in collector.calls]
                syntax_guard = "definition"
            if (
                editing and self._verification_commands and self._verification_trusted
                and getattr(self._provider, "local_actions", False) is True
            ):
                syntax_guard = "verified"

            if self._compactor and collector.usage:
                # 锚点按"发送时 conv 条数"计（reminder 视图与 conv 同长）
                self._compactor.observe_usage(
                    collector.usage, len(conv.messages)
                )

            if (
                collector.stop_reason in {"length", "max_tokens"}
                and editing and owns_turn and buffered
                and getattr(self._provider, "local_actions", False) is True
                and self._team.options.repair_once and not retried_short
                and n + 2 <= self.max_iterations
            ):
                capacity = self._team.remaining_requests()
                if capacity is None or capacity >= 2:
                    # 不拼接残缺 JSON，不执行或留存本次草稿里的任何工具调用。
                    retried_short = True
                    progress.pending_fix = True
                    self._team.feedback = (
                        "上次回复达到单次输出上限，整条回复已丢弃，本次未执行其中的任何工具。"
                        "已成功的先前操作仍有效。只选择下一处完整的小改动，单独调用工具，"
                        "不要一次改写大量文件。若已完成或有阻碍，简短说明实际结果。"
                    )
                    yield CoordinationOut("本机输出被截断，丢弃草稿后在剩余额度内重试一次")
                    continue

            if verify_claim and not collector.calls and claims_change(
                collector.text, command_attempted=progress.command_attempted
            ):
                # 此处只检查实际修改证据。拒绝过权限或执行过非读工具时不触发重试。
                await turn.wait_for_delegates()
                if not turn.changed_workspaces():
                    capacity = self._team.remaining_requests()
                    if (
                        self._team.options.repair_once and progress.only_read
                        and not progress.correction_sent and n + 2 <= self.max_iterations
                        and (capacity is None or capacity >= 2)
                        and collector.stop_reason not in TRUNCATED_STOP_REASONS
                    ):
                        progress.correction_sent = True
                        self._team.feedback = (
                            "本轮没有写入记录，无法确认已修改。请重新核对用户要求和实际工具结果。"
                            "确需改动且已获授权时才用工具处理并验证。若无需修改、缺少权限"
                            "或需要用户确认，直接说明，不能声称已经写入。"
                        )
                        yield CoordinationOut("只读调查后缺少修改记录，重新核对一次")
                        continue
                    reply = "本轮没有写入记录，无法确认修改已完成。"
                    if not progress.command_attempted:
                        reply += "也没有执行验证命令。"
                    conv.add_assistant(reply, [])
                    yield TextOut(reply)
                    yield AgentDone(
                        "truncated" if collector.stop_reason in TRUNCATED_STOP_REASONS
                        else "verification_skipped"
                    )
                    return
            if verify_pass and not collector.calls and claims_tests_passed(collector.text):
                reply = "当前版本缺少成功的验证命令记录，无法确认测试通过。"
                if turn.changes or turn.omitted:
                    reply = "本轮有文件修改记录。" + reply
                conv.add_assistant(reply, [])
                yield TextOut(reply)
                status = "verification_failed" if progress.command_failed else "verification_skipped"
                yield AgentDone(
                    "truncated" if collector.stop_reason in TRUNCATED_STOP_REASONS else status
                )
                return
            if buffered and collector.text and (
                not hold or collector.calls
                or collector.stop_reason in TRUNCATED_STOP_REASONS
            ):
                yield TextOut(collector.text)
            if collector.stop_reason in TRUNCATED_STOP_REASONS:
                if collector.text:
                    conv.add_assistant(collector.text, [])
                yield AgentDone("truncated")
                return

            if not hold or collector.calls:
                conv.add_assistant(collector.text, collector.calls)
            if not collector.calls:
                reason: StopReason = "completed"
                if owns_turn and not self._ctx.allow_read_only:
                    try:
                        await turn.wait_for_delegates()
                    except asyncio.CancelledError:
                        yield AgentDone("cancelled")
                        return
                    # 如果只需修改部分目标，在可信验收前补一次复核。
                    # 有原文可核的反馈才需主任务重新判断，避免重复执行验证命令。
                    if (
                        hold and n < self.max_iterations
                        and self._team.needs_review(checkpoint=True)
                    ):
                        yield CoordinationOut("验收前独立复核本批文件变更")
                        await self._team.review()
                        yield CoordinationOut(self._team.summary())
                        if turn.coordination.workers[-1].verified_findings:
                            continue
                    pending_repair = hold and self._team.repairing and not self._team.repaired
                    if pending_repair:
                        reason = "verification_failed"
                    for workspace in ([] if pending_repair else turn.changed_workspaces()):
                        async for check in self._verify(workspace):
                            turn.verification.append(check)
                            yield check
                            if check.status == "cancelled":
                                yield AgentDone("cancelled")
                                return
                            if check.status == "failed":
                                reason = "verification_failed"
                            elif check.status == "skipped" and reason == "completed":
                                reason = "verification_skipped"
                if hold:
                    capacity = self._team.remaining_requests()
                    if (
                        reason == "verification_failed" and self._team.options.repair_once
                        and not self._team.repairing and n + 2 <= self.max_iterations
                        and (capacity is None or capacity >= 2)
                    ):
                        if self._team.needs_review(checkpoint=True, failed=True):
                            yield CoordinationOut("验收失败，独立复核实际修改")
                            await self._team.review(failure_log="\n".join(
                                item.output[-16000:] for item in turn.verification
                                if item.status == "failed" and item.workspace == str(self._ctx.cwd)
                            )[-16000:])
                            yield CoordinationOut(self._team.summary())
                        self._team.verification_feedback()
                        if await self._refresh_for_repair(progress, conv.messages[-1]):
                            yield CoordinationOut("主任务重新读取已修改的短文件")
                        yield CoordinationOut("验证未通过，反馈给主智能体修复一次")
                        continue
                    reply = collector.text
                    if reason != "completed":
                        reply = "验证未通过，任务尚未完成。请查看本轮验证记录。"
                    conv.add_assistant(reply, [])
                    if reply:
                        yield TextOut(reply)
                yield AgentDone(reason)
                return

            # ---- 工具执行（分批：只读并发段 / 非只读串行）----
            results: dict[str, ToolResult] = {}
            before_reads = None
            if self._compactor and any(c.name == "read_file" for c in collector.calls):
                before_reads = self._ctx.read_spans.copy()
            interrupted = False
            targets = {
                call.id: str(self._ctx.cwd / call.input["path"])
                for call in collector.calls
                if self._learning and call.name in {"read_file", "edit_file"}
                and isinstance(call.input, dict) and isinstance(call.input.get("path"), str)
            }
            try:
                async for out in self._execute(
                    collector.calls, syntax_guard=syntax_guard
                ):
                    yield out
                    if isinstance(out, ToolCallEnd):
                        results[out.id] = out.result
                        if self._team and out.name in {"agent", "send_message"}:
                            self._team.reconsider = False
                        if self._team and self._team.repairing and not out.result.is_error:
                            tool = self._reg.get(out.name)
                            if out.name in {"write_file", "edit_file"} or (tool and tool.may_change_workspace):
                                self._team.repaired = True
                        if self._learning:
                            self._learning.record(
                                out.name, out.result, target=targets.get(out.id, "")
                            )
                        if out.name == "skill" and self._ctx.allowed_tools is not None:
                            tools = self._reg.specs_filtered(
                                read_only_only=self._ctx.allow_read_only,
                                allowed=self._ctx.allowed_tools,
                            )
                            if turn and turn.coordination.block_delegation:
                                tools = [t for t in tools if t.name not in {"agent", "send_message"}]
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
            if before_reads is not None:
                progress.bind_reads(self._ctx, before_reads, conv.messages[-1])
            if self._team and self._team.tracks_progress:
                progress.observe(
                    collector.calls, results, track_pages=syntax_guard == "verified",
                    track_links=syntax_guard == "verified",
                )
            if interrupted:
                yield AgentDone("cancelled")
                return

            prior_edit, last_line_edit = last_line_edit, ""
            if (
                syntax_guard == "verified" and len(collector.calls) == 1
                and (attempt := collector.calls[0]).name == "edit_file"
                and type(self._reg.get("edit_file")) is EditFileTool
                and isinstance(attempt.input, dict)
                and isinstance(path := attempt.input.get("path"), str)
                and type(attempt.input.get("start_line")) is int
                and (outcome := results.get(attempt.id))
            ):
                if not outcome.is_error:
                    last_line_edit = path
                elif (
                    prior_edit and path == prior_edit and n + 2 <= self.max_iterations
                    and outcome.content.startswith("请先用 read_file 直接读取完整的目标行")
                    and await self._refresh_for_repair(progress, conv.messages[-1], stale_path=path)
                ):
                    yield CoordinationOut("编辑行号已过期，主任务已重新读取目标文件")

            if (
                editing and n + 2 <= self.max_iterations and progress.command_failed
                and len(collector.calls) == 1 and collector.calls[0].name == "run_command"
                and isinstance(collector.calls[0].input, dict)
                and collector.calls[0].input.get("command") in self._verification_commands
                and await self._refresh_for_repair(progress, conv.messages[-1])
            ):
                yield CoordinationOut("主任务重新读取已修改的短文件")

            if self._team and n < self.max_iterations and self._team.revisit_plan():
                tools = [t for t in tools if t.name not in {"agent", "send_message"}]
                yield CoordinationOut(f"并行调查 · {turn.coordination.reason}")
                await self._team.investigate()
                yield CoordinationOut(self._team.summary())

            if (
                self._team
                and n < self.max_iterations
                and self._team.needs_review(
                    checkpoint=progress.command_succeeded or progress.command_failed,
                    failed=progress.command_failed,
                    has_verification=bool(
                        self._verification_commands and self._verification_trusted
                    ),
                )
            ):
                yield CoordinationOut("独立复核本批文件变更")
                failure_log = ""
                last = collector.calls[-1]
                outcome = results.get(last.id)
                if (
                    self._verification_trusted and progress.command_failed
                    and last.name == "run_command" and isinstance(last.input, dict)
                    and last.input.get("command") in self._verification_commands
                    and outcome and outcome.executed and outcome.exit_code not in (None, 0)
                ):
                    failure_log = outcome.content
                await self._team.review(failure_log=failure_log)
                yield CoordinationOut(self._team.summary())

            # ---- 未知工具连击防线 ----
            if all(b.is_error and b.content.startswith(_UNKNOWN_PREFIX) for b in blocks):
                unknown_streak += 1
            else:
                unknown_streak = 0
            if unknown_streak >= self.unknown_tool_limit:
                yield AgentDone("unknown_tool")
                return

        yield AgentDone("max_iterations")

    async def _verify(self, workspace: Path) -> AsyncIterator[VerificationOut]:
        context = replace(self._ctx, cwd=workspace, allowed_tools=None)
        for command in self._verification_commands:
            if not self._verification_trusted:
                yield VerificationOut(command, "skipped", None, "工作区尚未授信", str(workspace))
                continue
            try:
                result = await self._reg.execute(context, "run_command", {"command": command})
            except asyncio.CancelledError:
                yield VerificationOut(command, "cancelled", None, workspace=str(workspace))
                return
            status = "skipped"
            if result.exit_code == 0:
                status = "passed"
            elif result.executed or result.exit_code is not None:
                status = "failed"
            yield VerificationOut(command, status, result.exit_code, result.content, str(workspace))

    async def _execute(
        self, calls, *, syntax_guard=None
    ) -> AsyncIterator[AgentEvent]:
        """按调用序分批执行：连续 read_only 段 TaskGroup，非只读串行。

        is_read_only 对未知工具返回 False，未知名自动归入串行段，
        registry.execute 统一回灌"未知工具"错误。
        """
        n, i = len(calls), 0
        edit_ctx = self._ctx
        read_ctx = (
            replace(self._ctx, compact_reads=True)
            if syntax_guard == "verified"
            else self._ctx
        )
        if syntax_guard or {"read_file", "edit_file"} <= {c.name for c in calls}:
            edit_ctx = replace(
                self._ctx,
                visible_reads=self._ctx.read_spans.copy(),
                syntax_guard=syntax_guard,
            )
        while i < n:
            if self._reg.is_read_only(calls[i].name):
                # 收集连续只读段
                j = i
                while j < n and self._reg.is_read_only(calls[j].name):
                    j += 1
                seg = calls[i:j]
                for c in seg:
                    yield ToolCallStart(c.id, c.name, c.input)
                async with asyncio.TaskGroup() as group:
                    jobs = [
                        group.create_task(
                            self._reg.execute(
                                read_ctx if c.name == "read_file" else self._ctx,
                                c.name,
                                c.input or {},
                            )
                        )
                        for c in seg
                    ]
                for c, job in zip(seg, jobs):
                    yield ToolCallEnd(c.id, c.name, job.result())
                i = j
            else:
                c = calls[i]
                yield ToolCallStart(c.id, c.name, c.input)
                ctx = edit_ctx if c.name in {"edit_file", "write_file"} else self._ctx
                r = await self._reg.execute(ctx, c.name, c.input or {})
                yield ToolCallEnd(c.id, c.name, r)
                i += 1
