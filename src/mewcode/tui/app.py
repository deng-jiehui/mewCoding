"""异步 REPL 主循环：prompt → 斜杠命令 / 流式问答 → 渲染。"""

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

from mewcode.config import Config
from mewcode.conversation import Conversation
from mewcode.errors import ProviderError
from mewcode.prompt import SYSTEM_PROMPT, render_banner
from mewcode.providers.base import Done, Provider, TextDelta
from mewcode.tui.renderer import StreamRenderer

_HELP = """\
[bold]可用命令[/]
  /help    显示本帮助
  /clear   清空对话历史
  /exit    退出（同 /quit、Ctrl+D）

流式输出中按 Esc 或 Ctrl+C 中断当前生成"""

_HISTORY_DIR = Path.home() / ".mewcode"


class _KeyWatcher:
    """流式期间监听 Esc 按键 → cancel 生成任务。

    守护线程以 cbreak/kbhit 方式读单字符；Ctrl+C 走 KeyboardInterrupt 主路径，
    此处顺带捕获 \x03 兜底。终端不支持时静默退化（Ctrl+C 依然可用）。
    """

    def __init__(self, task: asyncio.Task) -> None:
        self._task = task
        self._stop = threading.Event()
        self._fd: int | None = None
        self._old_attrs = None
        self._thread: threading.Thread | None = None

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
        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc) -> bool:
        self._stop.set()
        if self._old_attrs is not None and self._fd is not None:
            import termios

            termios.tcsetattr(self._fd, termios.TCSADRAIN, self._old_attrs)
        return False

    def _run_nt(self) -> None:
        import msvcrt

        while not self._stop.is_set() and not self._task.done():
            if msvcrt.kbhit():
                if msvcrt.getwch() in ("\x1b", "\x03"):
                    self._task.cancel()
                    return
            else:
                time.sleep(0.05)

    def _run_posix(self) -> None:
        import select

        while not self._stop.is_set() and not self._task.done():
            r, _, _ = select.select([self._fd], [], [], 0.05)
            if r and os.read(self._fd, 1) in (b"\x1b", b"\x03"):
                self._task.cancel()
                return


async def run_repl(config: Config, provider: Provider) -> int:
    console = Console()
    render_banner(console, protocol=config.protocol, model=config.model)
    console.print("[dim]输入 /help 查看命令 · Esc/Ctrl+C 中断生成 · Ctrl+D 退出[/]")

    _HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    session: PromptSession = PromptSession(
        history=FileHistory(_HISTORY_DIR / "history"),
        auto_suggest=AutoSuggestFromHistory(),
        bottom_toolbar=f"{config.protocol} · {config.model}",
    )
    conv = Conversation()
    renderer = StreamRenderer(console)
    system = config.system_prompt or SYSTEM_PROMPT

    async def ask(text: str) -> None:
        conv.add("user", text)
        parts: list[str] = []
        done = False

        async def consume() -> None:
            nonlocal done
            async for ev in provider.stream(conv.messages, system=system):
                renderer.feed(ev)
                if isinstance(ev, TextDelta):
                    parts.append(ev.text)
                elif isinstance(ev, Done):
                    done = True

        task = asyncio.create_task(consume())
        renderer.begin()
        with patch_stdout(), _KeyWatcher(task):
            try:
                await task
            except asyncio.CancelledError:
                console.print("\n[dim]── 已取消 ──[/]")
            except KeyboardInterrupt:
                task.cancel()
                console.print("\n[dim]── 已取消 ──[/]")
            except ProviderError as e:
                console.print(f"\n[red]错误：{e}[/]")
            finally:
                renderer.end()
        # spec §6：中断/失败的半截回复不入历史；user 消息保留
        if done:
            conv.add("assistant", "".join(parts))

    while True:
        try:
            text = (await session.prompt_async("❯ ")).strip()
        except EOFError:  # Ctrl+D
            console.print("[dim]再见[/]")
            return 0
        except KeyboardInterrupt:  # 空输入上的 Ctrl+C：清行继续
            continue

        if not text:
            continue
        if text.startswith("/"):
            cmd = text.lower()
            if cmd in ("/exit", "/quit"):
                console.print("[dim]再见[/]")
                return 0
            elif cmd == "/clear":
                conv.clear()
                console.print("[dim]历史已清空[/]")
            elif cmd == "/help":
                console.print(_HELP)
            else:
                console.print(f"[yellow]未知命令 {text}，输入 /help 查看可用命令[/]")
            continue
        await ask(text)
