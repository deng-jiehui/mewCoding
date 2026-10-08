"""异步 REPL 主循环：prompt → 斜杠命令 / 流式问答（含单轮工具闭环）。"""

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
from mewcode.providers.base import Done, Provider, TextDelta, ToolCallDone
from mewcode.providers.base import ToolResultBlock
from mewcode.tools.base import ToolContext
from mewcode.tools.registry import ToolRegistry
from mewcode.tui.renderer import StreamRenderer, emit_line

_HELP = """\
可用命令：
  /help    显示本帮助
  /clear   清空对话历史
  /exit    退出（同 /quit、Ctrl+D）

流式输出中按 Esc 或 Ctrl+C 中断当前生成"""

_HISTORY_DIR = Path.home() / ".mewcode"


class _KeyWatcher:
    """流式期间监听 Esc 按键 → cancel 当前任务。

    守护线程以 cbreak/kbhit 方式读单字符；Ctrl+C 走 KeyboardInterrupt 主路径，
    此处顺带捕获 \x03 兜底。终端不支持时静默退化（Ctrl+C 依然可用）。
    """

    def __init__(self, task: asyncio.Task) -> None:
        self._task = task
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


def _arg_summary(call: ToolCallDone, width: int = 40) -> str:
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
    session: PromptSession = PromptSession(
        history=FileHistory(_HISTORY_DIR / "history"),
        auto_suggest=AutoSuggestFromHistory(),
        bottom_toolbar=f"{config.protocol} · {config.model}",
    )
    conv = Conversation()
    renderer = StreamRenderer()
    system = config.system_prompt or SYSTEM_PROMPT
    specs = registry.specs()

    async def confirm(name: str, detail: str) -> bool:
        """副作用工具执行前确认（在执行阶段调用，此时无 patch_stdout 干扰）。"""
        try:
            ans = await session.prompt_async(f'执行 {name}: "{detail}" ? [y/N] ')
        except (EOFError, KeyboardInterrupt):
            return False
        return ans.strip().lower() == "y"

    ctx = ToolContext(cwd=Path.cwd(), confirm=confirm)

    async def _stream_once() -> tuple[list[str], list[ToolCallDone], bool]:
        """发起一次流式请求，返回 (正文片段, 工具调用, 是否正常完成)。"""
        parts: list[str] = []
        calls: list[ToolCallDone] = []
        done = False

        async def consume() -> None:
            nonlocal done
            stream = provider.stream(conv.messages, system=system, tools=specs)
            async for ev in stream:
                renderer.feed(ev)
                if isinstance(ev, TextDelta):
                    parts.append(ev.text)
                elif isinstance(ev, ToolCallDone):
                    calls.append(ev)
                elif isinstance(ev, Done):
                    done = True

        task = asyncio.create_task(consume())
        with patch_stdout(), _KeyWatcher(task):
            try:
                await task
            except asyncio.CancelledError:
                emit_line("── 已取消 ──", "dim")
            except KeyboardInterrupt:
                task.cancel()
                emit_line("── 已取消 ──", "dim")
            finally:
                renderer.end()
        return parts, calls, done

    async def ask(text: str) -> None:
        conv.add("user", text)

        # 第一轮：模型答复或发起工具调用
        renderer.begin()
        try:
            parts, calls, done = await _stream_once()
        except ProviderError as e:
            emit_line(f"错误：{e}", "error")
            renderer.end()
            return
        if not done:
            return  # 中断：半截不入历史，user 消息保留（spec §6）
        conv.add_assistant("".join(parts), calls)
        if not calls:
            return  # 纯文本答复，结束

        # 工具执行阶段（不在 patch_stdout 内，confirm 可直接弹 prompt）
        results: list[ToolResultBlock] = []
        for call in calls:
            emit_line(f"▸ {call.name}({_arg_summary(call)})", "dim")
            try:
                r = await registry.execute(ctx, call.name, call.input or {})
            except (asyncio.CancelledError, KeyboardInterrupt):
                emit_line("  ── 已取消 ──", "dim")
                return
            if r.is_error:
                emit_line(f"  ✗ {_first_line(r.content)}", "warn")
            else:
                emit_line(f"  ✓ {r.content.count(chr(10)) + 1} 行", "dim")
            results.append(ToolResultBlock(call.id, r.content, r.is_error))
        conv.add_tool_results(results)

        # 第二轮：模型基于工具结果给出答复
        renderer.begin()
        try:
            parts2, calls2, done2 = await _stream_once()
        except ProviderError as e:
            emit_line(f"错误：{e}", "error")
            renderer.end()
            return
        if calls2:
            emit_line("（检测到连环调用，Phase 3 支持）", "dim")
        if done2:
            conv.add("assistant", "".join(parts2))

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
            elif cmd == "/help":
                emit_line(_HELP)
            else:
                emit_line(f"未知命令 {text}，输入 /help 查看可用命令", "warn")
            continue
        await ask(text)
