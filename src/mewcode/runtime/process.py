"""按 Run 管理命令。一个任务从启动预约到管道排空，始终拥有同一个进程组。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mewcode.tools.process import CommandOutput


class RunNotActiveError(RuntimeError):
    pass


class ProcessManager:
    """仅用于同一个事件循环。检查、登记、关闭入口之间没有 await。"""

    def __init__(self) -> None:
        self._runs: dict[str, set[asyncio.Task]] = {}
        self._closing: dict[str, asyncio.Future] = {}
        self._closed = False

    async def open_run(self, run_id: str) -> None:
        if self._closed or run_id in self._runs or run_id in self._closing:
            raise RunNotActiveError(f"无法开启 Run {run_id}")
        self._runs[run_id] = set()

    async def run(
        self, *, run_id: str, command: str, cwd: Path, timeout: float,
        isolated: bool | None = None,
    ) -> CommandOutput:
        from mewcode.tools.process import command_sandbox_enabled, run_shell

        jobs = self._runs.get(run_id)
        if jobs is None or self._closed:
            raise RunNotActiveError(f"Run {run_id} 已停止")
        if isolated is None:
            isolated = command_sandbox_enabled()
        # 在第一次让出事件循环前就登记，覆盖 OS 尚未返回进程句柄的窗口。
        job = asyncio.create_task(run_shell(command, cwd, timeout, isolated=isolated))
        jobs.add(job)
        try:
            return await job
        finally:
            jobs.discard(job)

    async def terminate_run(self, run_id: str) -> None:
        # Run 和 Session 可能同时关闭，后到者也必须等到同一批进程退出。
        pending = self._closing.get(run_id)
        if pending is None:
            jobs = self._runs.pop(run_id, None)
            if not jobs:
                return
            for job in jobs:
                if not job.cancelling():
                    job.cancel()
            pending = asyncio.gather(*jobs, return_exceptions=True)
            self._closing[run_id] = pending
            pending.add_done_callback(lambda _: self._closing.pop(run_id))
        await asyncio.shield(pending)

    async def close_run(self, run_id: str) -> None:
        await self.terminate_run(run_id)

    async def aclose(self) -> None:
        self._closed = True
        await asyncio.gather(*(self.close_run(key) for key in self._runs.keys() | self._closing.keys()))
