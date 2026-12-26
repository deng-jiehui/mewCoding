"""异步 REPL 主循环：prompt → 斜杠命令 / AgentLoop 事件消费。"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

from prompt_toolkit import PromptSession
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.patch_stdout import patch_stdout
from rich.console import Console

from mewcode.agent.events import (
    AgentDone,
    AgentError,
    CoordinationOut,
    Compacted,
    RoundStart,
    TextOut,
    ThinkOut,
    ToolCallEnd,
    ToolCallStart,
    UsageOut,
    VerificationOut,
)
from mewcode.agent.loop import AgentLoop
from mewcode.turn import TurnState
from mewcode.commands import (
    Command,
    CommandEnv,
    CommandRegistry,
    dispatch,
)
from mewcode.commands.builtins import register_builtins
from mewcode.commands.completer import CommandCompleter
from mewcode.compaction import Compactor
from mewcode.config import Config
from mewcode.conversation import Conversation
from mewcode.hooks.engine import HookEngine, HookReminder
from mewcode.memory.instructions import load_instructions
from mewcode.memory.notes import NoteStore
from mewcode.memory.session import SessionStore
from mewcode.permission import PermissionEngine
from mewcode.permission.workspace import is_trusted_workspace
from mewcode.prompt import render_banner
from mewcode.providers import create_provider
from mewcode.providers.base import Provider, TextDelta, ThinkingDelta
from mewcode.skills import scan_layers
from mewcode.skills.manager import SkillManager
from mewcode.skills.tool import SkillTool
from mewcode.subagent.coordination import Collaboration
from mewcode.evolution.adaptation import allow_legacy_note, learning_turn
from mewcode.subagent.manager import BackgroundManager
from mewcode.subagent.model import scan as scan_agent_roles
from mewcode.subagent.runner import RunnerDeps, launch_fork
from mewcode.subagent.tool import (
    AgentTool,
    SendMessageTool,
    TaskGetTool,
    TaskListTool,
    TaskStopTool,
)
from mewcode.sysprompt import (
    ChainReminder,
    NoticeReminder,
    PlanModeReminder,
    SkillReminder,
    build_env_block,
    build_system,
)
from mewcode.sysprompt.modules import PromptModule
from mewcode.tools.base import ToolContext
from mewcode.tools.registry import ToolRegistry
from mewcode.worktree.manager import WorktreeCfg, WorktreeManager
from mewcode.worktree.tool import (
    WorktreeEnterTool,
    WorktreeExitTool,
    WorktreeRemoveTool,
)
from mewcode.tui.renderer import StreamRenderer, emit_line

_MODES = ("strict", "default", "permissive")  # Shift+Tab 循环顺序

_HISTORY_DIR = Path.home() / ".mewcode"


class _KeyWatcher:
    """流式期间监听 Esc 按键 → cancel 当前任务（或 detach 前台子 Agent）。

    守护线程以 cbreak/kbhit 方式读单字符；Ctrl+C 走 KeyboardInterrupt 主路径，
    此处顺带捕获 \\x03 兜底（\\x03 恒取消，不触发 detach）。终端不支持时
    静默退化（Ctrl+C 依然可用）。paused 期间（如工具确认 prompt 在跑）不抢输入。
    ESC 双语义：subagent_active 置位（前台子 Agent 等待中）→ detach_event
    置位转后台；否则取消主任务。
    """

    def __init__(
        self,
        task: asyncio.Task,
        paused: threading.Event,
        subagent_active: threading.Event | None = None,
        detach_event: threading.Event | None = None,
    ) -> None:
        self._task = task
        self._paused = paused
        self._subagent_active = subagent_active
        self._detach = detach_event
        self._stop = threading.Event()
        self._fd: int | None = None
        self._old_attrs = None

    def __enter__(self) -> "_KeyWatcher":
        if not sys.stdin.isatty():
            return self
        try:
            if os.name == "nt":
                run = self._run_nt
            else:
                import termios
                import tty

                self._fd = sys.stdin.fileno()
                self._old_attrs = termios.tcgetattr(self._fd)
                tty.setcbreak(self._fd)
                run = self._run_posix
        except Exception:
            return self
        threading.Thread(target=run, daemon=True).start()
        return self

    def __exit__(self, *exc) -> bool:
        self._stop.set()
        if self._old_attrs is not None and self._fd is not None:
            import termios

            termios.tcsetattr(self._fd, termios.TCSADRAIN, self._old_attrs)
        return False

    def _should_cancel(self) -> bool:
        return not self._stop.is_set() and not self._paused.is_set()

    def _on_esc(self) -> None:
        """ESC：前台子 Agent 在跑 → detach；否则取消主任务。"""
        if (
            self._subagent_active is not None
            and self._subagent_active.is_set()
            and self._detach is not None
        ):
            self._detach.set()  # 转后台不取消，继续监听（下次 ESC 才杀主任务）
            return
        self._task.get_loop().call_soon_threadsafe(self._task.cancel)

    def _run_nt(self) -> None:
        import msvcrt

        while not self._stop.is_set() and not self._task.done():
            if self._paused.is_set():
                time.sleep(0.05)
            elif msvcrt.kbhit():
                ch = msvcrt.getwch()
                if ch == "\x03":
                    self._task.get_loop().call_soon_threadsafe(self._task.cancel)
                    return
                if ch == "\x1b":
                    self._on_esc()
            else:
                time.sleep(0.05)

    def _run_posix(self) -> None:
        import select

        while not self._stop.is_set() and not self._task.done():
            if self._paused.is_set():
                time.sleep(0.05)
                continue
            r, _, _ = select.select([self._fd], [], [], 0.05)
            if r:
                ch = os.read(self._fd, 1)
                if ch == b"\x03":
                    self._task.get_loop().call_soon_threadsafe(self._task.cancel)
                    return
                if ch == b"\x1b":
                    self._on_esc()


def _arg_summary(call: ToolCallStart, width: int = 40) -> str:
    """工具参数摘要：取第一个参数值截断展示。"""
    if not call.input:
        return ""
    k, v = next(iter(call.input.items()))
    s = str(v)
    if len(s) > width:
        s = s[: width - 3] + "..."
    return f'{k}="{s}"' if isinstance(v, str) else f"{k}={s}"


def _first_line(text: str, width: int = 120) -> str:
    line = text.splitlines()[0] if text.strip() else "(无输出)"
    return line if len(line) <= width else line[: width - 3] + "..."


def _fmt_tokens(n: int | None) -> str:
    if n is None:
        return "?"
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def _usage_line(usage: dict | None) -> str:
    """每轮用量摘要：in / out / 缓存读写（字段缺失则省略该项）。"""
    u = usage or {}
    parts = [
        f"in {_fmt_tokens(u.get('input_tokens'))}",
        f"out {_fmt_tokens(u.get('output_tokens'))}",
    ]
    if u.get("cache_read_input_tokens"):
        parts.append(f"cache_read {_fmt_tokens(u['cache_read_input_tokens'])}")
    if u.get("cache_creation_input_tokens"):
        parts.append(
            f"cache_write {_fmt_tokens(u['cache_creation_input_tokens'])}"
        )
    return " · ".join(parts)


def _skill_command(env: CommandEnv, name: str):
    """skill 斜杠入口工厂：shared 激活+送提示；fork 独立跑摘要回流。"""

    async def handler(host, args: str) -> None:
        mgr = env.skill_manager
        if env.tool_ctx.allow_read_only and name in mgr.index and mgr.index[name].mode == "fork":
            host.show("计划模式下不能运行独立技能", "warn")
            return
        skill, msg = await mgr.activate(name, args)
        if skill is None:
            host.show(msg, "warn")
            return
        if skill.stub.mode == "fork":
            host.show(f"  · skill {name} 独立执行中", "dim")
            previous = env.tool_ctx.turn
            turn = TurnState(plan=list(previous.plan) if previous else [])
            summary = await mgr.run_fork(skill, args, replace(env.tool_ctx, turn=turn))
            await host.send_prompt(
                f"[{name} 独立执行结果]\n{summary}\n请向用户汇报要点。", turn=turn,
            )
        else:
            await host.send_prompt(args or f"请按 {name} 的 SOP 指令执行")

    return handler


async def run_repl(
    config: Config,
    provider: Provider,
    registry: ToolRegistry,
    permission: PermissionEngine,
) -> int:
    console = Console()
    render_banner(console, protocol=config.protocol, model=config.model)
    emit_line("输入 /help 查看命令 · Esc/Ctrl+C 中断生成 · Ctrl+D 退出", "dim")

    _HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    plan_policy: PlanModeReminder | None = None

    # Shift+Tab 循环切换权限模式（输入态生效；/mode 命令为兜底路径）
    kb = KeyBindings()

    @kb.add("s-tab")
    def _cycle_mode(event) -> None:
        i = _MODES.index(permission.mode)
        permission.mode = _MODES[(i + 1) % len(_MODES)]
        emit_line(f"权限模式 → {permission.mode}", "dim")
        event.app.invalidate()

    # 权限弹窗独立 session：与主输入框各持一个 Application，
    # 结构性规避 "Application is already running" 重入冲突
    ask_session: PromptSession = PromptSession()
    conv = Conversation()
    renderer = StreamRenderer()
    compactor = Compactor(
        Path.cwd(), config.protocol, config.context_window, config.max_tokens
    )

    # ---- 记忆三件套：指令文件 / 会话存档 / 自动笔记 ----
    cwd, home = Path.cwd(), Path.home()
    trusted = is_trusted_workspace(cwd, home)
    instr_blocks = (
        load_instructions(cwd, home) if config.memory_enabled else []
    )
    note_store = NoteStore(cwd, home) if config.memory_enabled else None
    session_store = SessionStore(cwd) if config.session_persist else None
    if session_store is not None:
        removed = session_store.gc()
        if removed:
            emit_line(f"已清理 {removed} 个过期会话存档", "dim")
        session_store.bind(conv)
        session_store.new_session()
        conv.listener = session_store

    # ---- Phase 10：Skill 三级扫描 + 管理器 ----
    skill_roots = [
        ("user", home / ".mewcode" / "skills"),
        ("builtin", Path(__file__).parent.parent / "skills" / "builtin"),
    ]
    if trusted:
        skill_roots.insert(0, ("project", cwd / ".mewcode" / "skills"))
    known_tools = {s.name for s in registry.specs()} | {"skill"}
    skill_index, skill_errors = scan_layers(skill_roots, known_tools)
    for e in skill_errors:
        emit_line(f"skill 警告: {e}", "warn")
    skill_manager = SkillManager(
        registry, config, create_provider, conv,
        skill_index, skill_errors, known_tools,
    )
    registry.register(SkillTool(skill_manager))  # 系统级激活入口
    skill_reminder = SkillReminder(skill_manager)

    # ---- Phase 9：命令注册中心（冲突即启动期炸） ----
    env = CommandEnv(
        conv=conv, compactor=compactor, provider=provider, config=config,
        permission=permission, session_store=session_store,
        note_store=note_store, skill_manager=skill_manager,
    )
    cmd_registry = CommandRegistry()
    register_builtins(cmd_registry, env)
    for stub in skill_index.values():
        cmd_registry.register(Command(
            name=stub.name,
            handler=_skill_command(env, stub.name),
            kind="prompt", desc=stub.desc,
            usage=f"/{stub.name} [参数]", arg_hint="skill 参数",
        ))

    session: PromptSession = PromptSession(
        key_bindings=kb,
        history=FileHistory(_HISTORY_DIR / "history"),
        auto_suggest=AutoSuggestFromHistory(),
        completer=CommandCompleter(cmd_registry),
        bottom_toolbar=lambda: (
            f"{config.protocol} · {config.model}"
            + (" · [PLAN]" if plan_policy else " · [DEFAULT]")
            + ("" if permission.mode == "default" else f" · {permission.mode}")
        ),
    )

    # 权限确认走 Future 通道：工厂产单次 Future，弹窗在独立 task 里
    # 每个请求仅取消自己的弹窗，避免干扰已由后台接管的任务。
    ask_paused = threading.Event()   # 弹窗期间暂停按键监听，防 watcher 抢输入
    prompt_lock = asyncio.Lock()     # 并发工具调用共用同一 Application，弹窗必须串行
    prompt_tasks: set[asyncio.Task] = set()

    def permission_ask(name: str, detail: str) -> asyncio.Future:
        """人在回路弹窗工厂：返回 Future，UI 侧 y/a/p/n 经 set_result 回传。"""
        fut: asyncio.Future = asyncio.get_running_loop().create_future()

        async def _prompt() -> None:
            try:
                async with prompt_lock:
                    ask_paused.set()
                    try:
                        ans = await ask_session.prompt_async(
                            f'权限确认 ▸ {name}("{detail}")\n'
                            "[y] 本次 / [a] 本会话 / [p] 永久 / [n] 拒绝: "
                        )
                    finally:
                        ask_paused.clear()
                if not fut.done():
                    fut.set_result(ans.strip().lower() or "n")
            except (EOFError, KeyboardInterrupt, asyncio.CancelledError):
                if not fut.done():
                    fut.set_result("n")

        task = asyncio.create_task(_prompt())
        prompt_tasks.add(task)
        task.add_done_callback(prompt_tasks.discard)
        fut.add_done_callback(lambda done: task.cancel() if done.cancelled() else None)
        return fut

    ctx = ToolContext(
        cwd=Path.cwd(), permission=permission, permission_ask=permission_ask,
        subagent_active=threading.Event(), detach_event=threading.Event(),
    )
    env.tool_ctx = ctx  # fork 执行复用同一 ctx 模板（权限管线继承）

    # ---- Phase 13：Worktree（非 git 仓库降级 None，不阻塞启动） ----
    wt_raw = config.worktrees
    worktree_mgr = await WorktreeManager.create(
        cwd,
        cfg=WorktreeCfg(
            link_dirs=tuple(
                str(d) for d in (wt_raw.get("link_dirs") or ())
            ),
            max_age_hours=float(wt_raw.get("max_age_hours") or 24.0),
        ),
        warn=lambda t: emit_line(t, "warn"),
    )
    ctx.worktree_manager = worktree_mgr
    if worktree_mgr is not None:
        registry.register(WorktreeEnterTool(worktree_mgr))
        registry.register(WorktreeExitTool(worktree_mgr))
        registry.register(WorktreeRemoveTool(worktree_mgr))
        # .session 恢复：上次会话停在 worktree 里 → 自动回进
        saved_wt = worktree_mgr.read_session()
        if saved_wt is not None:
            ctx.worktree_root = ctx.cwd
            ctx.cwd = saved_wt
            ctx.worktree = saved_wt
            emit_line(f"已恢复 worktree: {saved_wt.name}", "dim")

        async def _sweep() -> None:
            n = await worktree_mgr.sweep()
            if n:
                emit_line(f"已清理 {n} 个过期 worktree", "dim")

        ctx.session.start_job(_sweep())

    def build_extra() -> list[PromptModule]:
        """system 可选模块装配：指令/记忆索引/Skill 索引（ask 与 fork 共用）。"""
        extra: list[PromptModule] = list(instr_blocks)
        if note_store is not None:
            for scope, label in (
                ("user", "用户记忆"), ("project", "项目记忆")
            ):
                idx = note_store.index_text(scope)
                if idx:
                    extra.append(
                        PromptModule(
                            f"mem:{scope}", f"# {label}索引\n{idx}",
                            cache=False,
                        )
                    )
        skills_idx = skill_manager.index_text()
        if skills_idx:
            extra.append(
                PromptModule("skills:index", skills_idx, cache=False)
            )
        return extra

    # ---- Phase 11：Hook 引擎（三层 hooks.yaml，mtime 懒热更） ----
    hook_paths = [home / ".mewcode" / "hooks.yaml"]
    if trusted:
        hook_paths[:0] = [cwd / ".mewcode" / "hooks.local.yaml", cwd / ".mewcode" / "hooks.yaml"]
    hook_engine = HookEngine(
        hook_paths,
        log=lambda t: emit_line(t, "warn"),
        # agent 动作 → fork 后台；名称调用期解析（装配顺序后向引用）
        agent_runner=lambda p: task_manager.spawn(
            launch_fork(p, runner_deps), "hook", p
        ),
        cwd=lambda: ctx.cwd,
    )
    hook_reminder = HookReminder(hook_engine)
    hooks_started = False

    # ---- Phase 12：SubAgent 四层角色 + 后台任务管理器 ----
    agent_roots = [
        ("user", home / ".mewcode" / "agents"),
        ("builtin", Path(__file__).parent.parent / "subagent" / "builtin"),
    ]
    if trusted:
        agent_roots.insert(0, ("project", cwd / ".mewcode" / "agents"))
        agent_roots.append(("plugin", cwd / ".mewcode" / "plugins" / "agents"))
    agent_roles, agent_warns = scan_agent_roles(agent_roots)
    for w in agent_warns:
        emit_line(w, "warn")
    task_manager = BackgroundManager()
    runner_deps = RunnerDeps(
        registry=registry, config=config, provider=provider,
        provider_factory=create_provider, rules=permission.rules,
        permission_ask=permission_ask, hooks=None,
        emit=lambda s: emit_line(s, "dim"),
        parent_ctx=ctx, parent_conv=conv,
        extra_modules=build_extra,
        worktree_mgr=worktree_mgr,
    )
    registry.register(AgentTool(task_manager, runner_deps, agent_roles))
    registry.register(TaskListTool(task_manager))
    registry.register(TaskGetTool(task_manager))
    registry.register(TaskStopTool(task_manager))
    registry.register(SendMessageTool(task_manager))
    env.task_manager = task_manager
    notice_reminder = NoticeReminder(task_manager)

    quit_requested = False

    class _Host:
        """CommandHost 的 TUI 实现：命令与 prompt_toolkit 之间的隔离层。"""

        def show(self, text: str, level: str = "info") -> None:
            emit_line(text, "dim" if level in ("info", "dim") else level)

        async def send_prompt(self, text: str, *, turn: TurnState | None = None) -> None:
            await ask(text, turn=turn)

        def set_plan(self, on: bool) -> None:
            nonlocal plan_policy
            plan_policy = PlanModeReminder() if on else None
            ctx.allow_read_only = on
            session.app.invalidate()

        def status_info(self) -> dict:
            sid = session_store.session_id if session_store else None
            return {"session_id": sid}

        def refresh_toolbar(self) -> None:
            session.app.invalidate()

        def quit(self) -> None:
            nonlocal quit_requested
            quit_requested = True

    host = _Host()

    async def ask(text: str, *, turn: TurnState | None = None) -> None:
        nonlocal hooks_started
        ctx.turn = turn or TurnState(plan=list(ctx.turn.plan) if ctx.turn else [])
        in_plan = plan_policy is not None
        hooks = hook_engine if not in_plan and permission.mode != "strict" else None
        ctx.hooks = runner_deps.hooks = hooks
        if hooks:
            if not hooks_started:
                hooks_started = True
                await hooks.fire("session_start", {"cwd": str(cwd)})
            await hooks.fire("user_message", {"text": text})
        conv.add("user", text)
        ctx.allow_read_only = in_plan
        # Skill 白名单每轮重算（激活态可变）
        ctx.allowed_tools = skill_manager.allowed()
        specs = registry.specs_filtered(
            read_only_only=in_plan, allowed=ctx.allowed_tools
        )

        # 记忆索引/Skill 索引每次 ask 重读（后台更新下一轮自然生效）
        loop = AgentLoop(
            provider,
            registry,
            ctx,
            max_iterations=config.max_iterations,
            reminder=ChainReminder(
                [plan_policy, skill_reminder, hook_reminder if hooks else None, notice_reminder]
            ),
            compactor=env.compactor,  # /clear 会重建，每次从 env 取
            verification_commands=config.verification_commands,
            verification_trusted=trusted,
            collaboration=Collaboration(config, text) if turn is None else None,
            learning=learning_turn(config, ctx.cwd, text, skill_manager) if turn is None else None,
        )
        modules = build_extra()
        if plan_text := ctx.turn.plan_text():
            modules.append(PromptModule("task:plan", f"# 当前任务进度\n{plan_text}", cache=False))
        agent = loop.run(
            conv,
            system=build_system(
                config, extra_modules=modules,
                env=build_env_block(ctx.cwd, config),  # cwd 随 worktree 动态
            ),
            tools=specs,
        )
        reason: str | None = None
        reply_parts: list[str] = []

        async def consume() -> None:
            nonlocal reason
            async for ev in agent:
                if isinstance(ev, RoundStart) and hooks:
                    await hooks.fire("round_start", {"round": ev.n})
                elif isinstance(ev, TextOut):
                    reply_parts.append(ev.text)
                    renderer.feed(TextDelta(ev.text))
                elif isinstance(ev, ThinkOut):
                    renderer.feed(ThinkingDelta(ev.text))
                elif isinstance(ev, ToolCallStart):
                    emit_line(f"▸ {ev.name}({_arg_summary(ev)})", "dim")
                elif isinstance(ev, ToolCallEnd):
                    r = ev.result
                    if r.is_error:
                        emit_line(f"  ✗ {_first_line(r.content)}", "warn")
                    else:
                        emit_line(f"  ✓ {r.content.count(chr(10)) + 1} 行", "dim")
                elif isinstance(ev, UsageOut):
                    emit_line(f"  · {_usage_line(ev.usage)}", "dim")
                elif isinstance(ev, CoordinationOut):
                    emit_line(f"  · {ev.message}", "dim")
                elif isinstance(ev, Compacted):
                    emit_line(f"  · 压缩[{ev.kind}]: {ev.detail}", "dim")
                elif isinstance(ev, AgentError):
                    emit_line(f"错误：{ev.message}", "error")
                elif isinstance(ev, VerificationOut):
                    state = {"passed": "通过", "failed": "未通过", "skipped": "未运行", "cancelled": "已取消"}
                    workspace = f" · {ev.workspace}" if ev.workspace else ""
                    emit_line(f"验证 · {state[ev.status]} · {ev.command}{workspace}",
                              "dim" if ev.status == "passed" else "warn")
                    if ev.output:
                        emit_line(ev.output, "dim")
                elif isinstance(ev, AgentDone):
                    reason = ev.reason

        renderer.begin()
        task = asyncio.create_task(consume())
        with patch_stdout(), _KeyWatcher(
            task, ask_paused, ctx.subagent_active, ctx.detach_event
        ):
            try:
                await task
            except asyncio.CancelledError:
                reason = "cancelled"
            except KeyboardInterrupt:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                reason = "cancelled"
            finally:
                renderer.end()

        if session_store is not None:
            try:
                session_store.save_turn(ctx.turn)
            except OSError as error:
                emit_line(f"无法保存本轮改动记录：{error}", "warn")

        if reason == "cancelled":
            emit_line("── 已取消 ──", "dim")
        elif reason == "max_iterations":
            emit_line("⚠ 已达迭代上限，任务未完成", "warn")
        elif reason == "truncated":
            emit_line("⚠ 模型输出达到上限，任务未完成", "warn")
        elif reason == "unknown_tool":
            emit_line("⚠ 模型连续调用了未知工具，已停止", "warn")

        # 自然停止 → assistant_message hook + 后台笔记更新（异常全吞不打断）
        if reason == "completed" and hooks:
            await hooks.fire(
                "assistant_message", {"text": "".join(reply_parts)}
            )
        if reason == "completed" and not in_plan and note_store is not None:
            if turn is None and allow_legacy_note(text) and note_store.should_update(text):
                reply = "".join(reply_parts)

                async def _update() -> None:
                    try:
                        n = await note_store.update(provider, text, reply)
                        if n:
                            emit_line(f"  · 记忆更新 {n} 条", "dim")
                    except Exception:
                        pass  # best-effort，静默

                ctx.session.start_job(_update())

    try:
        while True:
            try:
                text = (await session.prompt_async("❯ ")).strip()
            except EOFError:  # Ctrl+D
                emit_line("再见", "dim")
                return 0
            except KeyboardInterrupt:  # 空输入上的 Ctrl+C：清行继续
                continue

            if not text:
                continue
            # 分流：/ 开头走命令分发（本地/UI/prompt），其余进 ask() 对话通道
            if text.startswith("/"):
                await dispatch(text, host, cmd_registry)
                if quit_requested:
                    emit_line("再见", "dim")
                    return 0
                continue
            await ask(text)
    finally:
        try:
            if hooks_started:
                await hook_engine.fire("session_end", {})
            await hook_engine.aclose()
        finally:
            await task_manager.cancel_all()
            for prompt in prompt_tasks:
                prompt.cancel()
            await asyncio.gather(*prompt_tasks, return_exceptions=True)
            await ctx.session.aclose()
