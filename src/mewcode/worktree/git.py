"""git 子进程封装 + 只读查询助手。

全部 asyncio 子进程（不阻塞 loop）；解码 utf-8 优先、失败回落系统编码
（Windows git 输出可能是 GBK）。
"""

from __future__ import annotations

import asyncio
import locale
from pathlib import Path


async def _git(cwd: Path, *args: str) -> tuple[int, str, str]:
    """`git -C cwd args` → (exit, stdout, stderr)。"""
    async def execute():
        proc = await asyncio.create_subprocess_exec(
            "git", "-C", str(cwd), *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await proc.communicate()
        return proc.returncode, out, err

    # 写 Git 元数据的命令完成后才能释放 worktree 锁。
    task = asyncio.create_task(execute())
    try:
        code, out_b, err_b = await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise

    def dec(b: bytes) -> str:
        try:
            return b.decode("utf-8")
        except UnicodeDecodeError:
            return b.decode(locale.getpreferredencoding(False),
                            errors="replace")

    return code, dec(out_b).strip(), dec(err_b).strip()


async def repo_root(cwd: Path) -> Path | None:
    """cwd 所在仓库根；非 git 仓库 → None。"""
    code, out, _ = await _git(cwd, "rev-parse", "--show-toplevel")
    if code != 0 or not out:
        return None
    return Path(out).resolve()


def is_worktree(path: Path) -> bool:
    """纯 fs 判定（快速恢复门槛）：worktree 目录里 .git 是指针文件。"""
    return path.is_dir() and (path / ".git").is_file()


async def is_dirty(path: Path) -> bool:
    """未提交变更（含未追踪文件）。"""
    code, out, _ = await _git(path, "status", "--porcelain")
    return code == 0 and bool(out)


async def unpushed_count(path: Path, base_branch: str) -> int:
    """wt 分支领先主分支的 commit 数（未推送工作量）。"""
    code, out, _ = await _git(
        path, "rev-list", "--count", f"{base_branch}..HEAD"
    )
    if code != 0 or not out.isdigit():
        return 0
    return int(out)


async def head_branch(cwd: Path) -> str:
    """主仓当前分支名（工作树对比基线）。"""
    code, out, _ = await _git(cwd, "rev-parse", "--abbrev-ref", "HEAD")
    return out if code == 0 and out != "HEAD" else "HEAD"
