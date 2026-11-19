"""路径沙箱：文件路径必须落在项目或调用方明确授予的目录内。

resolve() 先展开符号链接 / junction / ..，再做前缀判定，防逃逸。
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable


def check_path(
    path: str | None, cwd: Path, *, extra_roots: Iterable[Path] = (),
) -> str | None:
    """越界返回原因串；额外目录由授予方预先 resolve，不随链接重定向。"""
    if not path:
        return None
    root = cwd.resolve()
    try:
        target = (cwd / path).resolve()  # strict=False：不存在的路径不抛
        if target.is_relative_to(root) or any(
            target.is_relative_to(extra) for extra in extra_roots
        ):
            return None
    except (OSError, RuntimeError) as e:
        return f"路径解析失败: {e}"
    return f"路径越界: {path} → {target}（项目根: {root}）"
