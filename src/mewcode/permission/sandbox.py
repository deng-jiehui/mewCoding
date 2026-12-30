"""路径沙箱：文件路径必须落在项目或调用方明确授予的目录内。

resolve() 先展开符号链接 / junction / ..，再做前缀判定，防逃逸。
"""

from __future__ import annotations

from pathlib import Path, PureWindowsPath
from typing import Iterable


def check_path(
    path: str | None, cwd: Path, *, extra_roots: Iterable[Path] = (),
) -> str | None:
    """越界返回原因串；额外目录由授予方预先 resolve，不随链接重定向。"""
    if not path:
        return None
    # 先检查实际文件名，再检查跨平台传入的上级目录写法。不能用转换结果替代原路径。
    path = str(path) if isinstance(path, Path) else path
    candidates = [path]
    if "\\" in path and ".." in PureWindowsPath(path).parts:
        candidates.append(path.replace("\\", "/"))
    try:
        root = cwd.resolve()
        roots = (root, *extra_roots)
        for candidate in candidates:
            target = (cwd / candidate).resolve()
            if not any(target.is_relative_to(base) for base in roots):
                return f"路径越界: {path} → {target}（项目根: {root}）"
    except (OSError, RuntimeError, ValueError) as e:
        return f"路径解析失败: {e}"
    return None
