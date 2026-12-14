"""真实进程与可控启动窗口，区分取消、超时和跨 Run 关闭。"""

import asyncio
import os
import shlex
import subprocess
import sys

import pytest

from mewcode.runtime import RunContext, SessionContext
from mewcode.runtime.process import ProcessManager, RunNotActiveError
from mewcode.tools import RunCommandTool, ToolContext

pytestmark = pytest.mark.integration


def command(code):
    argv = [sys.executable, "-c", code]
    return shlex.join(argv) if os.name == "posix" else subprocess.list2cmdline(argv)


SLEEP = command("import time; time.sleep(20)")


@pytest.fixture
def spawning(monkeypatch):
    # run_shell uses create_subprocess_shell on Windows and exec on POSIX.
    spawn_name = (
        "create_subprocess_shell" if os.name == "nt"
        else "create_subprocess_exec"
    )
    spawn = getattr(asyncio, spawn_name)
    created = asyncio.Queue()
    release = asyncio.Event()

    async def delayed(*args, **kwargs):
        proc = await spawn(*args, **kwargs)
        created.put_nowait(proc)
        await release.wait()
        return proc

    monkeypatch.setattr(asyncio, spawn_name, delayed)
    return created, release


async def test_command_timeout_reaps_process(tmp_path, spawning):
    created, release = spawning
    release.set()
    manager = ProcessManager()
    await manager.open_run("r")
    with pytest.raises(TimeoutError):
        await manager.run(run_id="r", cwd=tmp_path, command=SLEEP, timeout=0.05, isolated=False)
    assert created.get_nowait().returncode is not None
    await manager.aclose()


async def test_command_cancel_reaps_process(tmp_path, spawning):
    created, release = spawning
    release.set()
    ctx = ToolContext(tmp_path)
    ctx.run = RunContext(ctx.session, tmp_path)
    await ctx.run.start()
    tool = RunCommandTool(isolated=False)
    task = asyncio.create_task(tool.run(ctx, SLEEP))
    proc = await asyncio.wait_for(created.get(), 5)
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert proc.returncode is not None
    await ctx.run.finish("cancelled")
    assert (await tool.run(ctx, SLEEP)).is_error
    assert created.empty()


async def test_pending_start_races_close_and_rejects_late_command(tmp_path, spawning):
    created, release = spawning
    manager = ProcessManager()
    await manager.open_run("a")
    args = dict(run_id="a", command=SLEEP, cwd=tmp_path, timeout=10, isolated=False)
    call = asyncio.create_task(manager.run(**args))
    proc = await asyncio.wait_for(created.get(), 5)
    closing = asyncio.create_task(manager.terminate_run("a"))
    await asyncio.sleep(0)
    try:
        session_close = asyncio.create_task(manager.aclose())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not closing.done() and not session_close.done()
        with pytest.raises(RunNotActiveError):
            await manager.run(**args)
    finally:
        release.set()
        await asyncio.gather(closing, session_close)
    assert proc.returncode is not None
    with pytest.raises(asyncio.CancelledError):
        await call


async def test_repeated_cancel_during_start_waits_for_reap(tmp_path, spawning):
    created, release = spawning
    manager = ProcessManager()
    await manager.open_run("r")
    task = asyncio.create_task(manager.run(
        run_id="r", command=SLEEP, cwd=tmp_path, timeout=5, isolated=False,
    ))
    proc = await asyncio.wait_for(created.get(), 5)
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert proc.returncode is not None
    await manager.aclose()


async def test_cancel_one_run_does_not_kill_other_run(tmp_path, spawning):
    created, release = spawning
    release.set()
    session = SessionContext()
    manager = session.process_manager
    tasks, processes = [], []
    for key in ("a", "b"):
        await manager.open_run(key)
        tasks.append(asyncio.create_task(manager.run(
            run_id=key, command=SLEEP, cwd=tmp_path, timeout=10, isolated=False,
        )))
        processes.append(await asyncio.wait_for(created.get(), 5))
    try:
        await manager.close_run("a")
        assert processes[0].returncode is not None
        assert processes[1].returncode is None and not tasks[1].done()
    finally:
        await session.aclose()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert all(p.returncode is not None for p in processes)
    with pytest.raises(RunNotActiveError):
        await manager.open_run("c")


@pytest.mark.skipif(os.name != "posix", reason="POSIX 进程组")
async def test_command_cancel_reaps_stubborn_grandchild(tmp_path):
    worker = (
        "import signal,time; from pathlib import Path; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "Path('ready').touch(); time.sleep(0.5); Path('late').touch()"
    )
    parent = command(f"import subprocess,sys; subprocess.run([sys.executable, '-c', {worker!r}])")
    task = asyncio.create_task(RunCommandTool(isolated=False).run(ToolContext(tmp_path), parent))
    async with asyncio.timeout(5):
        while not (tmp_path / "ready").exists():
            await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.55)
    assert not (tmp_path / "late").exists()


async def test_session_close_joins_jobs():
    session = SessionContext()
    ended = asyncio.Event()

    async def worker():
        try:
            await asyncio.Future()
        finally:
            ended.set()

    session.start_job(worker())
    await asyncio.sleep(0)
    await session.aclose()
    assert ended.is_set()


@pytest.mark.skipif(os.name != "posix", reason="POSIX 进程组")
async def test_successful_shell_does_not_leave_redirected_background_child(tmp_path):
    worker = command("import time; from pathlib import Path; time.sleep(0.4); Path('late').touch()")
    result = await RunCommandTool(isolated=False).run(ToolContext(tmp_path), f"{worker} >/dev/null 2>&1 &")
    assert result.exit_code == 0
    await asyncio.sleep(0.5)
    assert not (tmp_path / "late").exists()
