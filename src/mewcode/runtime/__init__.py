"""会话与单次 Agent 执行的资源边界。"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from uuid import uuid4

from mewcode.runtime.process import ProcessManager


@dataclass
class SessionJobs:
    _jobs: set[asyncio.Task] = field(default_factory=set)

    def start_job(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._jobs.add(task)
        task.add_done_callback(self._finished)

    def _finished(self, task: asyncio.Task) -> None:
        self._jobs.discard(task)
        if not task.cancelled() and (error := task.exception()):
            logging.getLogger(__name__).warning("会话任务失败: %s", error)

    async def aclose(self) -> None:
        for job in self._jobs:
            job.cancel()
        await asyncio.gather(*self._jobs, return_exceptions=True)


@dataclass
class SessionContext(SessionJobs):
    process_manager: ProcessManager = field(default_factory=ProcessManager)

    async def aclose(self) -> None:
        await super().aclose()
        await self.process_manager.aclose()


@dataclass
class RunContext:
    session: SessionContext
    cwd: Path
    run_id: str = field(default_factory=lambda: uuid4().hex, init=False)
    state: Literal["created", "active", "cancelling", "completed", "failed", "cancelled"] = field(
        default="created", init=False,
    )

    async def start(self) -> None:
        if self.state != "created":
            raise RuntimeError("每次执行需要新的 RunContext")
        await self.session.process_manager.open_run(self.run_id)
        self.state = "active"

    async def finish(self, reason: str) -> None:
        if self.state != "active":
            return
        if reason == "cancelled":
            self.state = "cancelling"
        await self.session.process_manager.close_run(self.run_id)
        if reason == "cancelled":
            self.state = "cancelled"
        elif reason == "completed":
            self.state = "completed"
        else:
            self.state = "failed"
