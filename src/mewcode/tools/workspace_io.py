"""在实际访问文件时约束工作区边界。"""

from __future__ import annotations

import os
import stat
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterator


@dataclass(frozen=True)
class WorkspaceFile:
    root: Path
    path: Path
    stream: BinaryIO
    created: bool


def _posix_open(target: Path, writable: bool, create: bool, stack: ExitStack) -> tuple[int, bool]:
    dir_flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open(target.anchor, dir_flags)
    stack.callback(os.close, parent)
    for part in target.parts[1:-1]:
        try:
            directory = os.open(part, dir_flags, dir_fd=parent)
        except FileNotFoundError:
            if not create:
                raise
            try:
                os.mkdir(part, dir_fd=parent)
            except FileExistsError:
                pass
            directory = os.open(part, dir_flags, dir_fd=parent)
        stack.callback(os.close, directory)
        parent = directory

    mode = os.O_RDWR if writable else os.O_RDONLY
    flags = mode | os.O_NOFOLLOW | os.O_NONBLOCK
    if create:
        try:
            return os.open(target.name, flags | os.O_CREAT | os.O_EXCL, 0o666, dir_fd=parent), True
        except FileExistsError:
            pass
    return os.open(target.name, flags, dir_fd=parent), False


@contextmanager
def open_workspace_file(
    cwd: Path, path: str | Path, *, writable: bool = False, create: bool = False,
) -> Iterator[WorkspaceFile]:
    root = cwd.resolve(strict=True)
    target = (root / path).resolve()
    if not target.is_relative_to(root) or target == root:
        raise PermissionError(f"沙箱：路径越界 {path}")

    with ExitStack() as stack:
        if os.name == "nt":
            from mewcode.tools.windows_file import open_file

            fd, created = open_file(target, writable, create, stack)
        else:
            fd, created = _posix_open(target, writable, create, stack)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError(f"仅支持普通文件：{path}")
            if writable and info.st_nlink > 1:
                raise PermissionError(f"沙箱：拒绝修改具有多个硬链接的文件 {path}")
            stream = os.fdopen(fd, "r+b" if writable else "rb")
        except BaseException:
            os.close(fd)
            raise
        with stream:
            yield WorkspaceFile(root, target, stream, created)
