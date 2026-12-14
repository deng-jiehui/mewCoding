"""HookEngine：fire 分发 + once/async 控制 + mtime 懒热更 + 失败隔离。

任何路径都不向主流程抛异常——失败只过 log 回调。
tool_pre 的"拦截"是返回值语义（deny 文本），不是异常。
"""

from __future__ import annotations

import asyncio
from collections import deque
from pathlib import Path
from typing import Callable

from mewcode.hooks.actions import render_tmpl, run_command, run_http
from mewcode.hooks.model import Hook, load_files


class HookEngine:
    def __init__(
        self,
        paths: list[Path],
        log: Callable[[str], None],
        agent_runner: Callable[[str], None] | None = None,
        *,
        cwd: Callable[[], Path] = Path.cwd,
    ) -> None:
        self._paths = list(paths)
        self._log = log
        self._agent_runner = agent_runner
        self._cwd = cwd
        self._rules, warns = load_files(self._paths)
        for w in warns:
            self._log(f"hook 警告: {w}")
        self._mtimes = self._stat()
        self._fired: set[int] = set()       # once：规则对象 id 集
        self._prompts: deque[str] = deque()  # prompt 动作注入队列
        self._tasks: set[asyncio.Task] = set()

    # ---- 内部 ----

    def _stat(self) -> list[float | None]:
        out = []
        for p in self._paths:
            try:
                out.append(p.stat().st_mtime)
            except OSError:
                out.append(None)
        return out

    def _maybe_reload(self) -> None:
        cur = self._stat()
        if cur == self._mtimes:
            return
        rules, warns = load_files(self._paths)
        for w in warns:
            self._log(f"hook 警告: {w}")
        self._rules = rules               # 原子换集
        self._mtimes = cur
        self._fired.clear()               # once 状态随新集重置

    def _matched(self, event: str, payload: dict):
        for hook in self._rules:
            if hook.event != event:
                continue
            try:
                if not hook.cond.eval(payload):
                    continue
            except Exception as e:
                self._log(f"hook {hook.source} 条件求值失败: {e}")
                continue
            if hook.action.once and id(hook) in self._fired:
                continue
            yield hook

    async def _run(self, hook: Hook, payload: dict) -> None:
        """同步执行单条命中（async 由 fire 包装成 task）。异常向上抛。"""
        a = hook.action
        if a.type == "command":
            code, out, err = await run_command(a, payload, self._cwd())
            if code != 0:
                self._log(
                    f"hook {hook.source} 命令退出码 {code}: {err[-200:]}"
                )
        elif a.type == "prompt":
            self._prompts.append(render_tmpl(a.text, payload))
        elif a.type == "http":
            code = await run_http(a, payload)
            self._log(f"hook {hook.source} http → {code}")
        elif a.type == "agent":
            if self._agent_runner is None:
                self._log(f"hook {hook.source} agent 动作未配置执行器")
            else:
                prompt = render_tmpl(a.prompt, payload)
                self._agent_runner(prompt)
                self._log(f"hook {hook.source} agent 动作已派发")

    # ---- 对外 ----

    async def fire(self, event: str, payload: dict | None = None) -> None:
        """非拦截类事件入口：匹配 → 分发（async 记任务）。失败隔离。"""
        payload = payload or {}
        try:
            self._maybe_reload()
        except Exception as e:
            self._log(f"hook 重载失败: {e}")
        for hook in self._matched(event, payload):
            self._fired.add(id(hook))
            try:
                if hook.action.async_:
                    t = asyncio.create_task(self._run(hook, payload))
                    self._tasks.add(t)
                    t.add_done_callback(self._tasks.discard)
                else:
                    await self._run(hook, payload)
            except Exception as e:
                self._log(f"hook {hook.source} 执行失败: {e}")

    async def tool_pre(
        self, tool_name: str, args: dict, arg: str | None
    ) -> str | None:
        """tool_pre 专用入口：返回 deny 原因（拦截）或 None（放行）。

        command 动作退出码非 0 = 拦截（-1 超时视为放行失败，记日志不拦）；
        其余动作类型在 tool_pre 上照常执行但结果丢弃。
        """
        payload = {"tool": tool_name, "args": args, "arg": arg or ""}
        try:
            self._maybe_reload()
        except Exception as e:
            self._log(f"hook 重载失败: {e}")
        for hook in self._matched("tool_pre", payload):
            self._fired.add(id(hook))
            try:
                if hook.action.type == "command":
                    code, out, err = await run_command(hook.action, payload, self._cwd())
                    if code == -1:
                        self._log(f"hook {hook.source} 超时（视为放行）")
                        continue
                    if code != 0:
                        return (
                            render_tmpl(hook.action.deny, payload)
                            or (err or out)[-200:]
                            or f"hook 拦截（退出码 {code}）"
                        )
                else:
                    await self._run(hook, payload)
            except Exception as e:
                self._log(f"hook {hook.source} 执行失败: {e}")
        return None

    async def aclose(self) -> None:
        """session_end：等待残余 async 任务（总超时 5s），超时取消。"""
        if not self._tasks:
            return
        _, pending = await asyncio.wait(self._tasks, timeout=5)
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


class HookReminder:
    """prompt 动作的注入通道：队列攒到下次请求，消费即清。"""

    def __init__(self, engine: HookEngine) -> None:
        self._engine = engine

    def reminder_for(self, _round_in_session: int) -> str | None:
        q = self._engine._prompts
        if not q:
            return None
        parts = list(q)
        q.clear()
        return "\n\n".join(parts)
