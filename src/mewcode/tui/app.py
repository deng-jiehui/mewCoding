"""异步 REPL 主循环：prompt → 斜杠命令 / AgentLoop 事件消费。"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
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
    Compacted,
    TextOut,
    ThinkOut,
    ToolCallEnd,
    ToolCallStart,
    UsageOut,
)
from mewcode.agent.loop import AgentLoop
from mewcode.compaction import Compactor
from mewcode.config import Config
from mewcode.conversation import Conversation
from mewcode.memory.instructions import load_instructions
from mewcode.memory.notes import NoteStore
from mewcode.memory.session import SessionStore
from mewcode.permission import PermissionEngine
from mewcode.prompt import render_banner
from mewcode.providers.base import (
    Provider,
    ReminderBlock,
    TextDelta,
    ThinkingDelta,
)
from mewcode.sysprompt import PlanModeReminder, build_system
from mewcode.sysprompt.modules import PromptModule
from mewcode.tools.base import ToolContext
from mewcode.tools.registry import ToolRegistry
from mewcode.tui.renderer import StreamRenderer, emit_line

_HELP = """\
可用命令：
  /help    显示本帮助
  /clear   清空对话历史
  /plan    进入计划模式（只读工具，先出方案）
  /do      退出计划模式，恢复全部工具
  /mode    查看或切换权限模式（strict | default | permissive）
           输入状态下按 Shift+Tab 也可循环切换
  /compact 手动压缩上下文（工具结果存盘 + 摘要）
  /resume  恢复历史会话（无参列表，/resume N 或 id 前缀加载）
  /memory  查看当前记忆索引
  /exit    退出（同 /quit、Ctrl+D）

流式输出中按 Esc 或 Ctrl+C 中断当前任务"""

_MODES = ("strict", "default", "permissive")  # Shift+Tab 循环顺序

_HISTORY_DIR = Path.home() / ".mewcode"


class _KeyWatcher:
    """流式期间监听 Esc 按键 → cancel 当前任务。

    守护线程以 cbreak/kbhit 方式读单字符；Ctrl+C 走 KeyboardInterrupt 主路径，
    此处顺带捕获 \\x03 兜底。终端不支持时静默退化（Ctrl+C 依然可用）。
    paused 期间（如工具确认 prompt 在跑）不抢输入。
    """

    def __init__(self, task: asyncio.Task, paused: threading.Event) -> None:
        self._task = task
        self._paused = paused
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

    def _run_nt(self) -> None:
        import msvcrt

        while not self._stop.is_set() and not self._task.done():
            if self._paused.is_set():
                time.sleep(0.05)
            elif msvcrt.kbhit():
                if msvcrt.getwch() in ("\x1b", "\x03"):
                    self._task.cancel()
                    return
            else:
                time.sleep(0.05)

    def _run_posix(self) -> None:
        import select

        while not self._stop.is_set() and not self._task.done():
            if self._paused.is_set():
                time.sleep(0.05)
                continue
            r, _, _ = select.select([self._fd], [], [], 0.05)
            if r and os.read(self._fd, 1) in (b"\x1b", b"\x03"):
                self._task.cancel()
                return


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

    session: PromptSession = PromptSession(
        key_bindings=kb,
        history=FileHistory(_HISTORY_DIR / "history"),
        auto_suggest=AutoSuggestFromHistory(),
        bottom_toolbar=lambda: (
            f"{config.protocol} · {config.model}"
            + (" · PLAN" if plan_policy else "")
            + ("" if permission.mode == "default" else f" · {permission.mode}")
        ),
    )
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

    # 权限确认走 Future 通道：工厂产单次 Future，弹窗在独立 task 里
    # set_result 回传（永不阻塞）；取消竞态下由 ask() 清理段兜底送 "n"
    ask_paused = threading.Event()   # 弹窗期间暂停按键监听，防 watcher 抢输入
    prompt_lock = asyncio.Lock()     # 并发工具调用共用同一 Application，弹窗必须串行
    pending_asks: set[asyncio.Future] = set()
    prompt_tasks: set[asyncio.Task] = set()

    def permission_ask(name: str, detail: str) -> asyncio.Future:
        """人在回路弹窗工厂：返回 Future，UI 侧 y/a/p/n 经 set_result 回传。"""
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        pending_asks.add(fut)

        async def _prompt() -> None:
            ask_paused.set()
            try:
                async with prompt_lock:
                    ans = await ask_session.prompt_async(
                        f'权限确认 ▸ {name}("{detail}")\n'
                        "[y] 本次 / [a] 本会话 / [p] 永久 / [n] 拒绝: "
                    )
                if not fut.done():
                    fut.set_result(ans.strip().lower() or "n")
            except (EOFError, KeyboardInterrupt, asyncio.CancelledError):
                if not fut.done():
                    fut.set_result("n")
            finally:
                ask_paused.clear()
                pending_asks.discard(fut)
                prompt_tasks.discard(asyncio.current_task())

        prompt_tasks.add(asyncio.create_task(_prompt()))
        return fut

    ctx = ToolContext(
        cwd=Path.cwd(), permission=permission, permission_ask=permission_ask
    )

    async def ask(text: str) -> None:
        conv.add("user", text)
        in_plan = plan_policy is not None
        specs = registry.specs(read_only_only=in_plan)
        ctx.allow_read_only = in_plan

        # 记忆索引每次 ask 重读注入（后台更新下一轮自然生效）
        extra: list[PromptModule] = list(instr_blocks)
        if note_store is not None:
            for scope, label in (
                ("user", "用户记忆"), ("project", "项目记忆")
            ):
                idx = note_store.index_text(scope)
                if idx:
                    extra.append(
                        PromptModule(
                            f"mem:{scope}", f"# {label}索引\n{idx}", cache=False
                        )
                    )
        loop = AgentLoop(
            provider,
            registry,
            ctx,
            max_iterations=config.max_iterations,
            reminder=plan_policy,
            compactor=compactor,
        )
        agent = loop.run(
            conv,
            system=build_system(config, extra_modules=extra),
            tools=specs,
        )
        reason: str | None = None
        reply_parts: list[str] = []

        async def consume() -> None:
            nonlocal reason
            async for ev in agent:
                if isinstance(ev, TextOut):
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
                elif isinstance(ev, Compacted):
                    emit_line(f"  · 压缩[{ev.kind}]: {ev.detail}", "dim")
                elif isinstance(ev, AgentError):
                    emit_line(f"错误：{ev.message}", "error")
                elif isinstance(ev, AgentDone):
                    reason = ev.reason
                # RoundStart 静默

        renderer.begin()
        task = asyncio.create_task(consume())
        with patch_stdout(), _KeyWatcher(task, ask_paused):
            try:
                await task
            except asyncio.CancelledError:
                emit_line("── 已取消 ──", "dim")
            except KeyboardInterrupt:
                task.cancel()
                emit_line("── 已取消 ──", "dim")
            finally:
                renderer.end()
                # 取消竞态兜底：未答复的确认请求统一送 DENY_ONCE，不留泄漏
                for f in tuple(pending_asks):
                    if not f.done():
                        f.set_result("n")
                for t in tuple(prompt_tasks):
                    t.cancel()

        if reason == "max_iterations":
            emit_line("⚠ 已达迭代上限，任务未完成", "warn")
        elif reason == "unknown_tool":
            emit_line("⚠ 模型连续调用了未知工具，已停止", "warn")

        # 自然停止 → 触发判定 → 后台笔记更新（异常全吞不打断）
        if reason == "completed" and note_store is not None:
            if note_store.should_update(text):
                reply = "".join(reply_parts)

                async def _update() -> None:
                    try:
                        n = await note_store.update(provider, text, reply)
                        if n:
                            emit_line(f"  · 记忆更新 {n} 条", "dim")
                    except Exception:
                        pass  # best-effort，静默

                asyncio.create_task(_update())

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
        if text.startswith("/"):
            cmd = text.lower()
            if cmd in ("/exit", "/quit"):
                emit_line("再见", "dim")
                return 0
            elif cmd == "/clear":
                if session_store is not None:
                    session_store.new_session()  # 旧文件封存可 resume
                conv.clear()
                compactor = Compactor(
                    Path.cwd(), config.protocol,
                    config.context_window, config.max_tokens,
                )
                emit_line("历史已清空", "dim")
            elif cmd == "/memory":
                if note_store is None:
                    emit_line("记忆功能已禁用（memory_enabled=false）", "dim")
                else:
                    for scope, label in (
                        ("user", "用户记忆"), ("project", "项目记忆")
                    ):
                        idx = note_store.index_text(scope) or "（空）"
                        emit_line(f"── {label}索引 ──\n{idx}", "dim")
            elif cmd == "/resume" or cmd.startswith("/resume "):
                if session_store is None:
                    emit_line("会话存档已禁用（session_persist=false）", "warn")
                    continue
                arg = cmd[7:].strip()
                if not arg:
                    metas = session_store.list_sessions()
                    if not metas:
                        emit_line("没有可恢复的会话", "dim")
                    else:
                        lines = [
                            f"{i + 1}. {m.id}  {time.strftime('%m-%d %H:%M', time.localtime(m.mtime))}"
                            f"  {m.msg_count}条  {m.title}"
                            for i, m in enumerate(metas)
                        ]
                        emit_line(
                            "可恢复会话（/resume N 或 id 前缀）：\n"
                            + "\n".join(lines)
                        )
                    continue
                loaded = session_store.load(arg)
                if loaded is None:
                    emit_line(f"找不到会话 {arg}", "warn")
                    continue
                msgs, path, warns = loaded
                session_store.new_session()   # 封存旧档，换新文件续写
                conv.replace_range(0, len(conv.messages), msgs)
                gap_h = (time.time() - path.stat().st_mtime) / 3600
                if gap_h > 12:
                    span = (
                        f"{gap_h / 24:.0f} 天" if gap_h > 24
                        else f"{gap_h:.0f} 小时"
                    )
                    conv.add("user", [ReminderBlock(
                        f"本次会话恢复自 {span} 前，注意上下文时效"
                    )])
                for w in warns:
                    emit_line(f"  · {w}", "warn")
                # est 超阈值 → 自动先压一次
                _, cevs = await compactor.before_request(conv, provider)
                for ce in cevs:
                    emit_line(f"  · 压缩[{ce.kind}]: {ce.detail}", "dim")
                emit_line(f"已恢复会话 {path.stem}（{len(msgs)} 条消息）", "dim")
            elif cmd == "/compact":
                _, cevs = await compactor.before_request(
                    conv, provider, manual=True
                )
                for ce in cevs:
                    emit_line(f"  · 压缩[{ce.kind}]: {ce.detail}", "dim")
            elif cmd == "/plan":
                plan_policy = PlanModeReminder()
                emit_line("已进入计划模式（只读工具）· /do 退出", "dim")
            elif cmd == "/do":
                plan_policy = None
                emit_line("已退出计划模式，恢复全部工具", "dim")
            elif cmd == "/mode" or cmd.startswith("/mode "):
                parts = cmd.split()
                if len(parts) == 1:
                    emit_line(f"当前权限模式: {permission.mode}", "dim")
                elif parts[1] in ("strict", "default", "permissive"):
                    permission.mode = parts[1]
                    emit_line(f"权限模式已切换为 {parts[1]}", "dim")
                else:
                    emit_line(
                        "用法: /mode strict|default|permissive", "warn"
                    )
            elif cmd == "/help":
                emit_line(_HELP)
            else:
                emit_line(f"未知命令 {text}，输入 /help 查看可用命令", "warn")
            continue
        await ask(text)
