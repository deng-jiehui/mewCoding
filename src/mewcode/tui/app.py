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
from prompt_toolkit.patch_stdout import patch_stdout
from rich.console import Console

from mewcode.agent.events import (
    AgentDone,
    AgentError,
    TextOut,
    ThinkOut,
    ToolCallEnd,
    ToolCallStart,
)
from mewcode.agent.loop import AgentLoop
from mewcode.config import Config
from mewcode.conversation import Conversation
from mewcode.prompt import SYSTEM_PROMPT, render_banner
from mewcode.providers.base import Provider, TextDelta, ThinkingDelta
from mewcode.tools.base import ToolContext
from mewcode.tools.registry import ToolRegistry
from mewcode.tui.renderer import StreamRenderer, emit_line

_HELP = """\
可用命令：
  /help    显示本帮助
  /clear   清空对话历史
  /plan    进入计划模式（只读工具，先出方案）
  /do      退出计划模式，恢复全部工具
  /exit    退出（同 /quit、Ctrl+D）

流式输出中按 Esc 或 Ctrl+C 中断当前任务"""

_PLAN_SUFFIX = (
    "\n\n当前处于计划模式：你只能使用只读工具了解代码库，"
    "不要修改任何文件、不要执行命令。输出一个分步实施计划供用户确认。"
)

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


async def run_repl(
    config: Config, provider: Provider, registry: ToolRegistry
) -> int:
    console = Console()
    render_banner(console, protocol=config.protocol, model=config.model)
    emit_line("输入 /help 查看命令 · Esc/Ctrl+C 中断生成 · Ctrl+D 退出", "dim")

    _HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    plan_mode = False
    session: PromptSession = PromptSession(
        history=FileHistory(_HISTORY_DIR / "history"),
        auto_suggest=AutoSuggestFromHistory(),
        bottom_toolbar=lambda: (
            f"{config.protocol} · {config.model}"
            + (" · PLAN" if plan_mode else "")
        ),
    )
    conv = Conversation()
    renderer = StreamRenderer()
    base_system = config.system_prompt or SYSTEM_PROMPT

    # 确认 prompt 运行时暂停按键监听，避免 watcher 抢走 y/n 输入
    confirm_paused = threading.Event()

    async def confirm(name: str, detail: str) -> bool:
        """副作用工具执行前确认。"""
        confirm_paused.set()
        try:
            ans = await session.prompt_async(f'执行 {name}: "{detail}" ? [y/N] ')
        except (EOFError, KeyboardInterrupt):
            return False
        finally:
            confirm_paused.clear()
        return ans.strip().lower() == "y"

    ctx = ToolContext(cwd=Path.cwd(), confirm=confirm)

    async def ask(text: str) -> None:
        conv.add("user", text)
        specs = registry.specs(read_only_only=plan_mode)
        ctx.allow_read_only = plan_mode
        system = base_system + (_PLAN_SUFFIX if plan_mode else "")
        loop = AgentLoop(
            provider, registry, ctx, max_iterations=config.max_iterations
        )
        agent = loop.run(conv, system=system, tools=specs)
        reason: str | None = None

        async def consume() -> None:
            nonlocal reason
            async for ev in agent:
                if isinstance(ev, TextOut):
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
                elif isinstance(ev, AgentError):
                    emit_line(f"错误：{ev.message}", "error")
                elif isinstance(ev, AgentDone):
                    reason = ev.reason
                # RoundStart / UsageOut 静默

        renderer.begin()
        task = asyncio.create_task(consume())
        with patch_stdout(), _KeyWatcher(task, confirm_paused):
            try:
                await task
            except asyncio.CancelledError:
                emit_line("── 已取消 ──", "dim")
            except KeyboardInterrupt:
                task.cancel()
                emit_line("── 已取消 ──", "dim")
            finally:
                renderer.end()

        if reason == "max_iterations":
            emit_line("⚠ 已达迭代上限，任务未完成", "warn")
        elif reason == "unknown_tool":
            emit_line("⚠ 模型连续调用了未知工具，已停止", "warn")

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
                conv.clear()
                emit_line("历史已清空", "dim")
            elif cmd == "/plan":
                plan_mode = True
                emit_line("已进入计划模式（只读工具）· /do 退出", "dim")
            elif cmd == "/do":
                plan_mode = False
                emit_line("已退出计划模式，恢复全部工具", "dim")
            elif cmd == "/help":
                emit_line(_HELP)
            else:
                emit_line(f"未知命令 {text}，输入 /help 查看可用命令", "warn")
            continue
        await ask(text)
