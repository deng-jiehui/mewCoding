"""按发布资源生成内容版本；不把路径、动态输出或缓存当成版本。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


_IGNORED = {"__pycache__", ".cache", ".mewcode", "evals", "artifacts"}
_SCRIPTS = {".py", ".sh", ".ps1", ".cmd", ".bat", ".js", ".ts"}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_optional(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


def read_resources(stub, entry: bytes) -> dict[str, bytes | None]:
    """加载所需字节只读一次，缺失准备脚本保留为空，以兼容准备降级。"""
    root = stub.source.parent
    resources = {stub.source.name: entry}
    if stub.source.name == "SKILL.md":
        for directory in ("references", "scripts", "tools"):
            for path in sorted((root / directory).rglob("*")):
                relative = path.relative_to(root)
                if any(part in _IGNORED or part.startswith(".")
                       for part in relative.parts):
                    continue
                if directory == "scripts" and path.suffix not in _SCRIPTS:
                    continue
                if (directory == "tools"
                        and path.suffix not in {".py", ".json"}):
                    continue
                if (path.is_file()
                        and path.resolve().is_relative_to(root.resolve())):
                    resources[relative.as_posix()] = _read_optional(path)
    if stub.prepare and stub.prepare not in resources:
        path = root / stub.prepare
        resources[stub.prepare] = (
            _read_optional(path)
            if path.is_file() and path.resolve().is_relative_to(root.resolve())
            else None
        )
    return resources


def resource_version(resources: dict[str, bytes | None]):
    """文件名也进入摘要，重命名和缺失均会改变版本。"""
    hashes = tuple(
        (name, digest(data) if data is not None else None)
        for name, data in sorted(resources.items())
    )
    content_hash = digest(json.dumps(
        hashes, ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8"))
    return content_hash, hashes


def file_digest(path: Path) -> str | None:
    """使用时无法读到版本则标未知，不能回填激活时的旧 hash。"""
    try:
        return digest(path.read_bytes())
    except OSError:
        return None
