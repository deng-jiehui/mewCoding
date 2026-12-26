"""Windows 文件句柄校验，供工作区文件工具使用。"""

from __future__ import annotations

import ctypes
import msvcrt
import os
from contextlib import ExitStack
from ctypes import wintypes
from pathlib import Path

_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_create = _kernel.CreateFileW
_create.argtypes = (
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
)
_create.restype = wintypes.HANDLE
_close = _kernel.CloseHandle
_close.argtypes = (wintypes.HANDLE,)
_close.restype = wintypes.BOOL
_final_path = _kernel.GetFinalPathNameByHandleW
_final_path.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
_final_path.restype = wintypes.DWORD
_file_info = _kernel.GetFileInformationByHandleEx
_file_info.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
_file_info.restype = wintypes.BOOL

_INVALID_HANDLE = ctypes.c_void_p(-1).value
_OPEN_EXISTING = 3
_OPEN_ALWAYS = 4
_ALREADY_EXISTS = 183
_SHARE_READ_WRITE = 3
_FILE_READ_ATTRIBUTES = 0x80
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_OPEN_REPARSE = 0x00200000
_BACKUP_SEMANTICS = 0x02000000
_ATTR_REPARSE = 0x400
_ATTR_DIRECTORY = 0x10
_FILE_ATTRIBUTE_TAG_INFO = 9


def _win_path(path: Path) -> str:
    value = str(path)
    if value.startswith("\\\\"):
        return "\\\\?\\UNC\\" + value[2:]
    return "\\\\?\\" + value


def _checked_handle(path: Path, access: int, *, directory=False, create=False) -> tuple[int, bool]:
    flags = _OPEN_REPARSE | (_BACKUP_SEMANTICS if directory else 0)
    ctypes.set_last_error(0)
    handle = _create(_win_path(path), access, _SHARE_READ_WRITE, None,
                     _OPEN_ALWAYS if create else _OPEN_EXISTING, flags, None)
    error = ctypes.get_last_error()
    if handle == _INVALID_HANDLE:
        if error in (2, 3):
            raise FileNotFoundError(str(path))
        raise ctypes.WinError(error)
    try:
        attributes = (wintypes.DWORD * 2)()
        if not _file_info(handle, _FILE_ATTRIBUTE_TAG_INFO, attributes, ctypes.sizeof(attributes)):
            raise ctypes.WinError(ctypes.get_last_error())
        if attributes[0] & _ATTR_REPARSE or bool(attributes[0] & _ATTR_DIRECTORY) != directory:
            raise PermissionError(f"沙箱：文件或目录类型发生改变 {path}")
        actual = ctypes.create_unicode_buffer(32768)
        size = _final_path(handle, actual, len(actual), 0)
        if not size:
            raise ctypes.WinError(ctypes.get_last_error())
        if size >= len(actual) or Path(actual.value) != Path(_win_path(path)):
            raise PermissionError(f"沙箱：文件或目录位置发生改变 {path}")
        return handle, create and error != _ALREADY_EXISTS
    except BaseException:
        _close(handle)
        raise


def _reserved(part: str) -> bool:
    # Python 3.13 起使用 Windows 原生路径规则，旧版本保留兼容实现。
    if hasattr(os.path, "isreserved"):
        return os.path.isreserved(part)
    return Path(part).is_reserved()


def open_file(path: Path, writable: bool, create: bool, stack: ExitStack) -> tuple[int, bool]:
    """锁住已核验的目录，创建或打开终端文件后再次核验句柄。"""
    if any(":" in part or part.endswith((" ", ".")) or _reserved(part)
           for part in path.parts[1:]):
        raise PermissionError(f"沙箱：不支持的 Windows 路径 {path}")
    directory = Path(path.anchor)
    for part in path.parts[1:]:
        handle, _ = _checked_handle(directory, _FILE_READ_ATTRIBUTES, directory=True)
        stack.callback(_close, handle)
        directory = directory / part
        if create and directory != path:
            try:
                directory.mkdir()
            except FileExistsError:
                pass
    access = _GENERIC_READ | (_GENERIC_WRITE if writable else 0)
    handle, created = _checked_handle(path, access, create=create)
    try:
        mode = os.O_RDWR if writable else os.O_RDONLY
        return msvcrt.open_osfhandle(handle, mode | os.O_BINARY), created
    except BaseException:
        _close(handle)
        raise
