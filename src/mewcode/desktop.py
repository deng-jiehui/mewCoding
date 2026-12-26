"""JSON pipe protocol for the desktop application."""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import asdict
from itertools import count
from pathlib import Path
from threading import Event

import yaml

from mewcode.agent.events import (
    AgentDone, AgentError, Compacted, CoordinationOut, RoundStart, TextOut, ToolCallEnd, ToolCallStart, UsageOut,
    VerificationOut,
)
from mewcode.agent.loop import AgentLoop
from mewcode.turn import TurnState
from mewcode.compaction import Compactor
from mewcode.config import Config, parse_config
from mewcode.conversation import Conversation
from mewcode.errors import ConfigError
from mewcode.hooks.engine import HookEngine, HookReminder
from mewcode.hooks.model import load_files
from mewcode.mcp import connect_all, load_mcp_servers
from mewcode.memory.instructions import load_instructions
from mewcode.memory.notes import NoteStore
from mewcode.memory.session import SessionStore, truncate_dangling
from mewcode.permission import PermissionEngine
from mewcode.permission.workspace import is_trusted_workspace
from mewcode.providers import create_provider
from mewcode.providers.base import Message, ReminderBlock, TextBlock, ToolResultBlock, ToolUseBlock
from mewcode.skills.loader import scan_layers
from mewcode.skills.manager import SkillManager
from mewcode.skills.tool import SkillTool
from mewcode.subagent.coordination import Collaboration
from mewcode.evolution.adaptation import allow_legacy_note, learning_turn
from mewcode.subagent.manager import BackgroundManager
from mewcode.subagent.model import scan as scan_agent_roles
from mewcode.subagent.runner import RunnerDeps, launch_fork
from mewcode.subagent.tool import AgentTool, SendMessageTool, TaskGetTool, TaskListTool, TaskStopTool
from mewcode.sysprompt import build_system
from mewcode.sysprompt.env import build_env_block
from mewcode.sysprompt.modules import PromptModule
from mewcode.sysprompt.reminders import ChainReminder, NoticeReminder, SkillReminder
from mewcode.tools import ToolContext, default_registry
from mewcode.worktree.manager import WorktreeCfg, WorktreeManager
from mewcode.worktree.tool import WorktreeEnterTool, WorktreeExitTool, WorktreeRemoveTool

IDENTITY = (
    "# 身份\n你是 MewCode 桌面版的 AI 编程助手。"
    "你可以读取和修改项目文件、搜索代码，并通过工具执行命令。"
)
MODES = {"agent": "default", "plan": "default", "full": "permissive", "strict": "strict"}


def emit(kind: str, **fields) -> None:
    sys.stdout.write(json.dumps({"kind": kind, **fields}, ensure_ascii=True) + "\n")
    sys.stdout.flush()


async def receive() -> dict | None:
    line = await asyncio.to_thread(sys.stdin.buffer.readline)
    return json.loads(line) if line else None


def load_settings(settings: dict, cwd: Path, home: Path) -> tuple[Config, list[str]]:
    options = {}
    warnings = []
    for path in (home / ".mewcode/config.yaml", cwd / "mewcode.yaml"):
        try:
            if path.is_file():
                raw = yaml.safe_load(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    options.update(raw)
        except (ValueError, OSError, yaml.YAMLError) as error:
            warnings.append(f"无法读取 {path.name}：{error}")
    model = dict(protocol=settings.get("protocol", "openai"), model=settings.get("model") or "未配置",
                 base_url=settings.get("baseUrl") or "http://localhost", api_key="desktop")
    try:
        config = parse_config({**options, **model})
    except (ConfigError, AttributeError) as error:
        warnings.append(f"已使用默认引擎设置：{error}")
        config = Config(**model)
    config.api_key = settings.get("apiKey") or ""
    return config, warnings


def transcript(messages) -> list[dict]:
    result = []
    tools = {}
    for message in messages:
        for block in message.content:
            if isinstance(block, TextBlock) and block.text:
                result.append(dict(kind=message.role, text=block.text))
            elif isinstance(block, ToolUseBlock):
                card = dict(kind="tool", name=block.name, input=block.input)
                tools[block.id] = card
                result.append(card)
            elif isinstance(block, ToolResultBlock) and block.tool_use_id in tools:
                tools.pop(block.tool_use_id).update(text=block.content, failed=block.is_error)
    return result


async def serve(config: Config, warnings: list[str]) -> None:
    cwd, home = Path.cwd(), Path.home()
    trusted = is_trusted_workspace(cwd, home)
    package = Path(__file__).parent
    registry = default_registry(config.web_search)
    permission = PermissionEngine(cwd)
    rule_paths = dict(user=home / ".mewcode/rules.yaml",
                      project=cwd / ".mewcode/rules.yaml" if trusted else None,
                      local=cwd / ".mewcode/rules.local.yaml" if trusted else None)
    warnings.extend(permission.load_rules(**rule_paths))
    servers, mcp_warnings = load_mcp_servers(
        cwd / "mewcode.yaml" if trusted else None, home / ".mewcode/config.yaml"
    )
    warnings.extend(mcp_warnings)
    mcp = None
    hooks = None
    hooks_started = False
    hook_paths = [home / ".mewcode/hooks.yaml"]
    if trusted:
        hook_paths[:0] = [cwd / ".mewcode/hooks.local.yaml", cwd / ".mewcode/hooks.yaml"]
    pending: dict[int, asyncio.Future[str]] = {}
    identifiers = count(1)
    turn: asyncio.Task | None = None
    needs_repair = False

    def ask_permission(name: str, detail: str) -> asyncio.Future[str]:
        request_id = next(identifiers)
        future = asyncio.get_running_loop().create_future()
        pending[request_id] = future
        def settled(done: asyncio.Future) -> None:
            pending.pop(request_id, None)
            choice = None if done.cancelled() else done.result()
            emit("permission-closed", id=request_id, choice=choice)
        future.add_done_callback(settled)
        emit("permission", id=request_id, name=name, detail=detail)
        return future

    def note(message: str) -> None:
        emit("notice", message=message)

    def new_compactor() -> Compactor:
        return Compactor(cwd, config.protocol, config.context_window, config.max_tokens)

    provider = create_provider(config)
    context = ToolContext(cwd=cwd, permission=permission, permission_ask=ask_permission,
                          subagent_active=Event(), detach_event=Event())
    conv = Conversation()
    compactor = new_compactor()
    store = SessionStore(cwd)
    store.bind(conv)
    conv.listener = store if config.session_persist else None
    notes = NoteStore(cwd, home) if config.memory_enabled else None
    worktrees = await WorktreeManager.create(cwd, cfg=WorktreeCfg(
        link_dirs=tuple(map(str, config.worktrees.get("link_dirs") or ())),
        max_age_hours=float(config.worktrees.get("max_age_hours") or 24),
    ), warn=note)
    if worktrees is not None:
        context.worktree_manager = worktrees
        for tool in (WorktreeEnterTool(worktrees), WorktreeExitTool(worktrees), WorktreeRemoveTool(worktrees)):
            registry.register(tool)
        if saved := worktrees.read_session():
            context.worktree_root, context.cwd, context.worktree = cwd, saved, saved

    role_roots = [("user", home / ".mewcode/agents"), ("builtin", package / "subagent/builtin")]
    if trusted:
        role_roots.insert(0, ("project", cwd / ".mewcode/agents"))
        role_roots.append(("plugin", cwd / ".mewcode/plugins/agents"))
    roles, role_warnings = scan_agent_roles(role_roots)
    warnings.extend(role_warnings)
    tasks = BackgroundManager()

    def extra_modules() -> list[PromptModule]:
        modules = load_instructions(cwd, home) if config.memory_enabled else []
        if notes is not None:
            for scope, label in (("user", "用户记忆"), ("project", "项目记忆")):
                if text := notes.index_text(scope):
                    modules.append(PromptModule(f"mem:{scope}", f"# {label}\n{text}", cache=False))
        if index := skills.index_text():
            modules.append(PromptModule("skills:index", index, cache=False))
        return modules

    deps = RunnerDeps(registry=registry, config=config, provider=provider, provider_factory=create_provider,
                      rules=permission.rules, permission_ask=ask_permission, hooks=None, emit=note,
                      parent_ctx=context, parent_conv=conv, extra_modules=extra_modules, worktree_mgr=worktrees)
    for tool in (AgentTool(tasks, deps, roles), TaskListTool(tasks), TaskGetTool(tasks),
                 TaskStopTool(tasks), SendMessageTool(tasks)):
        registry.register(tool)
    known_tools = {spec.name for spec in registry.specs()} | {"skill"}
    skill_roots = [("user", home / ".mewcode/skills"), ("builtin", package / "skills/builtin")]
    if trusted:
        skill_roots.insert(0, ("project", cwd / ".mewcode/skills"))
    skill_index, skill_warnings = scan_layers(skill_roots, known_tools)
    warnings.extend(skill_warnings)
    skills = SkillManager(registry, config, create_provider, conv, skill_index, skill_warnings, known_tools)
    registry.register(SkillTool(skills))

    async def connect() -> None:
        nonlocal mcp
        if mcp is None:
            mcp = await connect_all(servers, registry)
            for warning in mcp.warnings:
                note(warning)

    async def select(ident: str | None) -> dict:
        nonlocal compactor, needs_repair
        history = store.read_history(ident) if ident else None
        await tasks.cancel_all()
        tasks.notices.clear()
        skills.clear_active()
        permission.rules.clear_session()
        context.allowed_tools = None
        compactor = new_compactor()
        store.select(ident)
        turns = store.turns() if ident else []
        context.turn = turns[-1] if turns else None
        conv.listener = None
        messages, needs_repair = truncate_dangling(history.messages) if history else ([], False)
        conv.replace_range(0, len(conv.messages), messages)
        conv.listener = store if config.session_persist else None
        return dict(id=ident, messages=transcript(history.transcript) if history else [],
                    repaired=needs_repair, badLines=history.bad_lines if history else 0)

    async def update_notes(text: str, reply: str) -> None:
        try:
            if notes is not None and (number := await notes.update(provider, text, reply)):
                note(f"记忆已更新 {number} 条")
        except Exception as error:
            note(f"记忆更新失败：{error}")

    async def run_turn(message: dict) -> None:
        nonlocal needs_repair, hooks_started
        reason = "error"
        draft: list[str] = []
        try:
            mode = message["mode"]
            context.allow_read_only = mode == "plan"
            permission.mode = MODES[mode]
            action = message["kind"]
            if action == "worktree":
                name = {"enter": "worktree_enter", "exit": "worktree_exit", "remove": "worktree_remove"}[message["action"]]
                allowed, context.allowed_tools = context.allowed_tools, None
                try:
                    result = await registry.execute(context, name, message["args"])
                finally:
                    context.allowed_tools = allowed
                emit("error" if result.is_error else "notice", message=result.content)
                reason = "error" if result.is_error else "completed"
                return
            if not config.api_key:
                raise ValueError("请先保存模型设置。")
            if action == "compact":
                _, events = await compactor.before_request(conv, provider, manual=True)
                for event in events:
                    emit("compacted", action=event.kind, detail=event.detail)
                reason = "completed"
                return
            await connect()
            text = message["text"]
            if config.session_persist and store.session_id is None:
                emit("session-started", id=store.new_session())
            context.turn = TurnState(plan=list(context.turn.plan) if context.turn else [])
            if needs_repair and config.session_persist:
                store.history_rebuilt()
                needs_repair = False
            conv.add("user", text)
            enabled_hooks = hooks if mode in ("agent", "full") else None
            context.hooks = deps.hooks = enabled_hooks
            if enabled_hooks:
                if not hooks_started:
                    hooks_started = True
                    await enabled_hooks.fire("session_start", {"cwd": str(cwd)})
                await enabled_hooks.fire("user_message", {"text": text})
            if skill_name := message.get("skill"):
                args = message.get("skillArgs", "")
                if mode in ("plan", "strict") and skill_index.get(skill_name) and skill_index[skill_name].mode == "fork":
                    raise ValueError("独立执行的技能需要执行或完全访问模式。")
                skill, detail = await skills.activate(skill_name, args)
                if skill is None:
                    raise ValueError(detail)
                if skill.stub.mode == "fork":
                    result = await skills.run_fork(skill, args, context)
                    conv.add("user", [ReminderBlock(f"技能 {skill_name} 的独立执行结果：\n{result}")])
            context.allowed_tools = skills.allowed()
            modules = extra_modules()
            if plan_text := context.turn.plan_text():
                modules.append(PromptModule("task:plan", f"# 当前任务进度\n{plan_text}", cache=False))
            if context.allow_read_only:
                modules.append(PromptModule("desktop_plan", "当前为只读模式。请分析并提供方案，不要修改文件或执行命令。"))
            loop = AgentLoop(provider, registry, context, max_iterations=config.max_iterations,
                             reminder=ChainReminder([SkillReminder(skills), NoticeReminder(tasks),
                                                     HookReminder(enabled_hooks) if enabled_hooks else None]),
                             compactor=compactor,
                             verification_commands=config.verification_commands,
                             collaboration=Collaboration(config, text),
                             learning=learning_turn(config, context.cwd, text, skills),
                             verification_trusted=trusted)
            reply = []
            async for event in loop.run(conv, system=build_system(config, extra_modules=modules,
                                        env=build_env_block(context.cwd, config), identity=IDENTITY),
                                        tools=registry.specs_filtered(read_only_only=context.allow_read_only,
                                                                      allowed=context.allowed_tools)):
                if isinstance(event, RoundStart):
                    draft.clear()
                    if enabled_hooks:
                        await enabled_hooks.fire("round_start", {"round": event.n})
                elif isinstance(event, TextOut):
                    reply.append(event.text)
                    draft.append(event.text)
                    emit("text", text=event.text)
                elif isinstance(event, ToolCallStart):
                    draft.clear()
                    emit("tool-start", id=event.id, name=event.name, input=event.input)
                elif isinstance(event, ToolCallEnd):
                    emit("tool-end", id=event.id, text=event.result.content, failed=event.result.is_error)
                elif isinstance(event, UsageOut) and event.usage:
                    emit("usage", usage=event.usage)
                elif isinstance(event, CoordinationOut):
                    emit("notice", message=event.message)
                elif isinstance(event, Compacted):
                    emit("compacted", action=event.kind, detail=event.detail)
                elif isinstance(event, AgentError):
                    emit("error", message=event.message)
                elif isinstance(event, VerificationOut):
                    emit("verification", **asdict(event))
                elif isinstance(event, AgentDone):
                    reason = event.reason
            if reason == "completed":
                if enabled_hooks:
                    await enabled_hooks.fire("assistant_message", {"text": "".join(reply)})
                if notes and not context.allow_read_only and allow_legacy_note(text) and notes.should_update(text):
                    context.session.start_job(update_notes(text, "".join(reply)))
        except asyncio.CancelledError:
            reason = "cancelled"
        except Exception as error:
            emit("error", message=str(error))
        finally:
            context.hooks = deps.hooks = None
            if config.session_persist and context.turn is not None:
                try:
                    store.save_turn(context.turn)
                except OSError as error:
                    emit("notice", message=f"无法保存本轮改动记录：{error}")
            if draft and reason in ("cancelled", "error") and config.session_persist:
                store.display_message(Message("assistant", "".join(draft)))
            emit("done", reason=reason)

    async def request(message: dict):
        nonlocal hooks, hooks_started
        operation, args = message["operation"], message["args"]
        active = turn is not None and not turn.done()
        def turn_records():
            records = store.turns()
            if context.turn and all(item.id != context.turn.id for item in records):
                records.append(context.turn)
            return records
        if operation == "history":
            query, archived = args["query"], args["archived"]
            rows = store.list_sessions(limit=None, query=query, archived=archived)
            return [dict(id=row.id, title=row.title, updatedAt=row.mtime * 1000, archived=row.archived)
                    for row in rows if row.title]
        if operation == "inspect":
            hook_rules, hook_warnings = load_files(hook_paths)
            instructions = load_instructions(cwd, home) if config.memory_enabled else []
            return dict(
                sessionId=store.session_id, persist=config.session_persist, memory=config.memory_enabled,
                messages=len(conv.messages), tokens=compactor.estimator.estimate(conv.messages),
                contextWindow=config.context_window, offloaded=len(compactor.offloader.state.seen_ids),
                workingDirectory=str(context.cwd), worktree=context.worktree.name if context.worktree else None,
                git=worktrees is not None, hooksEnabled=hooks is not None,
                hooks=[dict(event=rule.event, action=rule.action.type, source=rule.source) for rule in hook_rules],
                warnings=[*warnings, *hook_warnings, *(mcp.warnings if mcp is not None else [])],
                ruleFiles=[str(path) for path in rule_paths.values() if path and path.is_file()],
                instructions=[module.text for module in instructions],
                notes={scope: notes.index_text(scope) if notes else "" for scope in ("user", "project")},
                skills=[dict(name=stub.name, description=stub.desc, source=stub.layer, mode=stub.mode,
                             active=stub.name in skills.active_names()) for stub in skill_index.values()],
                roles=list(roles), background=config.enable_subagent_background,
                tasks=[dict(id=task.id, name=task.name, title=task.title, status=task.status,
                            result=task.result or task.error, usage=task.usage) for task in tasks.list()],
                mcp=[dict(name=server.name, connected=mcp is not None and server.name in mcp.handles)
                     for server in servers.values()],
                tools=[dict(name=spec.name, description=spec.description, readOnly=registry.is_read_only(spec.name))
                       for spec in registry.specs()],
                turnPlan=context.turn.plan_text() if context.turn else "",
                turns=[dict(id=item.id, changed=item.workspace_change_count(context.cwd),
                            undone=item.undone or str(context.cwd.resolve()) in item.undone_workspaces,
                            checks=item.summary())
                       for item in reversed(turn_records())
                       if item.changes or item.omitted or item.verification],
            )
        if operation in ("turn-diff", "turn-undo"):
            record = next((item for item in turn_records() if item.id == args["id"]), None)
            if record is None:
                raise ValueError("找不到指定轮次")
            if operation == "turn-diff":
                return record.diff()
            if active or args["mode"] == "plan" or not record.changes:
                raise ValueError("当前状态无法撤销文件改动")
            count = record.undo(context.cwd)
            if config.session_persist:
                store.save_turn(record)
            if context.turn and context.turn.id == record.id:
                context.turn = record
            return f"已还原 {count} 个文件"
        if operation == "task-stop":
            return tasks.stop(args["id"])
        if active:
            raise ValueError("请等待当前回复结束。")
        if operation == "select":
            return await select(args["id"])
        if operation == "rename":
            store.update(args["id"], title=args["title"])
        elif operation == "archive":
            store.update(args["id"], archived=args["archived"])
        elif operation == "delete":
            ident = args["id"]
            store.delete(ident)
            if store.session_id == ident:
                await select(None)
        elif operation == "connect":
            await connect()
        elif operation == "hooks":
            if args["enabled"] and hooks is None:
                hooks = HookEngine(
                    hook_paths, note, lambda prompt: tasks.spawn(launch_fork(prompt, deps), "hook", prompt),
                    cwd=lambda: context.cwd,
                )
            elif not args["enabled"] and hooks is not None:
                await hooks.aclose()
                hooks = None
                hooks_started = False
        elif operation == "task-send":
            ok, text = await tasks.send_message(args["id"], args["text"])
            if not ok:
                raise ValueError(text)
            return text
        else:
            raise ValueError("未知的桌面操作。")

    try:
        emit("ready", warnings=warnings)
        while (message := await receive()) is not None:
            kind = message["kind"]
            if kind in ("prompt", "compact", "worktree") and (turn is None or turn.done()):
                turn = asyncio.create_task(run_turn(message))
            elif kind == "request":
                try:
                    emit("response", id=message["id"], value=await request(message))
                except Exception as error:
                    emit("response", id=message["id"], error=str(error))
            elif kind == "answer":
                future = pending.get(message["id"])
                if future is not None and not future.done():
                    future.set_result(message["choice"])
            elif kind == "cancel" and turn is not None and not turn.done() and not turn.cancelling():
                turn.cancel()
    finally:
        if turn is not None and not turn.done():
            if not turn.cancelling():
                turn.cancel()
            await asyncio.gather(turn, return_exceptions=True)
        try:
            if hooks and hooks_started:
                await hooks.fire("session_end", {})
                await hooks.aclose()
        finally:
            for future in tuple(pending.values()):
                future.cancel()
            await tasks.cancel_all()
            await context.session.aclose()
            if mcp is not None:
                await mcp.aclose()


async def run() -> None:
    if (settings := await receive()) is not None:
        await serve(*load_settings(settings, Path.cwd(), Path.home()))


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except BrokenPipeError:
        pass
    except Exception as error:
        emit("fatal", message=str(error))
