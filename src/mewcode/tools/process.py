"""子进程执行、隔离和清理。"""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

_MACOS_PROFILE = """(version 1)
(deny default)
(allow process*)
(allow sysctl-read)
(allow mach-lookup)
(allow file-map-executable)
(allow file-read*)
(deny file-read-data (subpath (param "HOST_HOME")))
(allow file-read-data
    (subpath (param "WORKSPACE")) (subpath (param "SCRATCH"))
    (subpath (param "GIT_METADATA")))
(allow file-write*
    (literal "/dev/null")
    (subpath (param "WORKSPACE")) (subpath (param "SCRATCH")))
(deny file-write* (subpath (param "GIT_METADATA")))
"""

_ENV_KEYS = {"PATH", "LANG", "LC_ALL", "LC_CTYPE", "SYSTEMROOT", "WINDIR",
             "COMSPEC", "PATHEXT", "PYTHONIOENCODING"}


class IsolationError(RuntimeError):
    """无法以要求的隔离策略启动命令。"""


@dataclass(frozen=True)
class CommandOutput:
    exit_code: int
    stdout: str
    stderr: str


def command_sandbox_enabled() -> bool:
    return os.environ.get("MEWCODE_COMMAND_SANDBOX") != "off"


def _git_pointer(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        return ""
    with path.open(encoding="utf-8", errors="surrogateescape") as file:
        value = file.read(8193)
    return value.strip() if len(value) <= 8192 else ""


def _linked_git_dir(cwd: Path) -> Path | None:
    """仅承认具有正反指针的 Git worktree 管理目录。"""
    marker = cwd / ".git"
    try:
        text = _git_pointer(marker)
        if not text.startswith("gitdir: "):
            return None
        admin = (cwd / text.removeprefix("gitdir: ")).resolve(strict=True)
        common_pointer = _git_pointer(admin / "commondir")
        checkout_pointer = _git_pointer(admin / "gitdir")
        if not common_pointer or not checkout_pointer:
            return None
        common = (admin / common_pointer).resolve(strict=True)
        if (
            admin.parent == common / "worktrees"
            and (admin / checkout_pointer).resolve(strict=True) == marker
            and (common / "HEAD").is_file()
            and (common / "objects").is_dir()
        ):
            return common
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def _isolated_command(
    command: list[str], cwd: Path, scratch: Path, git_dir: Path | None,
) -> tuple[list[str], Path]:
    home = Path.home().resolve()
    if home.is_relative_to(cwd):
        raise IsolationError("命令隔离需要独立的项目目录")
    if sys.platform == "darwin":
        sandbox = Path("/usr/bin/sandbox-exec")
        if sandbox.is_file():
            return [
                str(sandbox), "-D", f"WORKSPACE={cwd}", "-D", f"SCRATCH={scratch}",
                "-D", f"HOST_HOME={home}",
                "-D", f"GIT_METADATA={git_dir or scratch / '.unused-git-metadata'}",
                "-p", _MACOS_PROFILE, *command,
            ], scratch
    if sys.platform.startswith("linux"):
        sandbox = shutil.which("bwrap")
        if sandbox:
            argv = [sandbox, "--unshare-all", "--die-with-parent", "--proc", "/proc",
                    "--dev", "/dev", "--dir", "/var", "--bind", str(scratch), "/tmp"]
            for path in ("/usr", "/bin", "/sbin", "/lib", "/lib64"):
                if Path(path).exists():
                    argv.extend(("--ro-bind", path, path))
            argv.extend(("--bind", str(cwd), str(cwd)))
            if git_dir is not None:
                argv.extend(("--ro-bind", str(git_dir), str(git_dir)))
            argv.extend(("--chdir", str(cwd), *command))
            return argv, Path("/tmp")
    raise IsolationError("本机缺少支持的命令隔离后端（macOS Seatbelt 或 Linux bubblewrap）")


async def _terminate_tree(proc: asyncio.subprocess.Process) -> None:
    if os.name == "posix":
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            # shell 可能先退出，组内仍有不响应 SIGTERM 的子进程。
            await asyncio.sleep(0.15)
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    elif proc.returncode is None:
        try:
            killer = await asyncio.create_subprocess_exec(
                "taskkill", "/PID", str(proc.pid), "/T", "/F",
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            await killer.wait()
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
    await proc.wait()


async def _reap(start: asyncio.Task, output: asyncio.Task | None) -> None:
    try:
        proc = await start
    except OSError:
        return  # 取消与启动失败同时发生，没有子进程需要清理。
    if output is None:
        output = asyncio.create_task(proc.communicate())
    await asyncio.gather(_terminate_tree(proc), output)


async def run_shell(
    command: str, cwd: Path, timeout: float, *, isolated: bool,
) -> CommandOutput:
    # Windows 的 cmd.exe /c 需要原始命令字符串。将它作为 create_subprocess_exec
    # 的一个 argv 参数会被 CRT 风格转义，cmd.exe 会把内层引号解释成字面字符。
    # create_subprocess_shell 会按平台规则构造 shell 命令行。
    if os.name == "nt":
        return await run_process(command, cwd, timeout, isolated=isolated)
    return await run_process(["/bin/sh", "-c", command], cwd, timeout, isolated=isolated)


async def run_process(
    argv: list[str] | str, cwd: Path, timeout: float, *,
    isolated: bool, data: bytes | None = None,
) -> CommandOutput:
    cwd = cwd.resolve()
    with TemporaryDirectory(prefix="mewcode-command-") as temp:
        scratch = Path(temp).resolve()
        env = {key: value for key, value in os.environ.items() if key in _ENV_KEYS}
        if isolated:
            if isinstance(argv, str):
                raise IsolationError(
                    "本机缺少支持的命令隔离后端（macOS Seatbelt 或 Linux bubblewrap）"
                )
            git_dir = _linked_git_dir(cwd)
            argv, shell_home = _isolated_command(argv, cwd, scratch, git_dir)
            if git_dir is not None:
                env["GIT_OPTIONAL_LOCKS"] = "0"
        else:
            shell_home = scratch
        for key in ("HOME", "TMPDIR", "TEMP", "TMP", "USERPROFILE"):
            env[key] = str(shell_home)
        options = ({"start_new_session": True} if os.name == "posix"
                   else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP})
        process_options = dict(
            cwd=cwd,
            env=env,
            stdin=asyncio.subprocess.PIPE if data is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **options,
        )
        if isinstance(argv, str):
            start = asyncio.create_task(asyncio.create_subprocess_shell(argv, **process_options))
        else:
            start = asyncio.create_task(asyncio.create_subprocess_exec(*argv, **process_options))
        output = None
        try:
            proc = await asyncio.shield(start)
            output = asyncio.create_task(proc.communicate(data))
            async with asyncio.timeout(timeout):
                out, err = await asyncio.shield(output)
            # 后台子进程可能已重定向输出，shell 正常返回也不代表进程组为空。
            if os.name == "posix":
                await _terminate_tree(proc)
        except (TimeoutError, asyncio.CancelledError):
            # 重复按 ESC 也必须等启动句柄返回、进程退出和管道排空。
            cleanup = asyncio.create_task(_reap(start, output))
            cancelled = False
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    cancelled = True
            cleanup.result()
            if cancelled:
                raise asyncio.CancelledError
            raise
        return CommandOutput(
            proc.returncode, out.decode("utf-8", errors="replace"),
            err.decode("utf-8", errors="replace"),
        )
