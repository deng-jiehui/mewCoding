"""路径沙箱：文件类工具的路径必须落在项目目录内。

resolve() 先展开符号链接 / junction / ..，再做前缀判定，防逃逸。
"""

from __future__ import annotations

from pathlib import Path


def check_path(path: str | None, cwd: Path) -> str | None:
    """越界返回原因串；安全或 path 为空返回 None。"""
    if not path:
        return None
    root = cwd.resolve()
    try:
        target = (cwd / path).resolve()  # strict=False：不存在的路径不抛
        portable = (cwd / path.replace("\\", "/")).resolve()
    except (OSError, RuntimeError) as e:
        return f"路径解析失败: {e}"
    for resolved in (target, portable):
        if not resolved.is_relative_to(root):
            return f"路径越界: {path} → {resolved}（项目根: {root}）"
    return None
