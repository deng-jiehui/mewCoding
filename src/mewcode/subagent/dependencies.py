"""用已授权的完整读取结果识别能由主任务一次处理的小型依赖链。"""

from __future__ import annotations

import ast
import re
import warnings
from pathlib import PurePosixPath

from mewcode.evolution.preferences import private

_RISK = re.compile(
    r"权限|鉴权|授权|安全|加密|认证|隔离|资金|支付|数据库迁移|删库|生产环境|"
    r"\b(?:auth(?:entication|orization)?|permissions?|security|crypto(?:graphy)?|"
    r"payments?|production|migration|isolation|deploy(?:ment)?)\b",
    re.IGNORECASE,
)


def small_modules(paths: tuple[str, ...], task: str) -> bool:
    return len(paths) <= 6 and related_python_paths(paths, task)


def related_python_paths(paths: tuple[str, ...], task: str) -> bool:
    """只检查用户点名的模块名与目录，不额外打开文件。"""
    if len(paths) < 2 or _RISK.search(task):
        return False
    files = [PurePosixPath(p) for p in paths]
    if len({p.parent for p in files}) != 1:
        return False
    return all(
        p.suffix == ".py"
        and p.stem.isidentifier()
        and p.stem != "__init__"
        and not private(p.as_posix())
        and len(p.as_posix()) <= 240
        for p in files
    )


def _imports(snippet: dict) -> set[str] | None:
    lines = snippet["excerpt"].splitlines()
    if not snippet["complete"] or not 1 <= len(lines) <= 60:
        return None
    source = "\n".join(line.partition("│")[2] for line in lines)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            module = ast.parse(source)
    except (SyntaxError, ValueError, OverflowError, RecursionError, MemoryError):
        return None
    names = set()
    for node in module.body:
        if isinstance(node, ast.Import):
            names.update(n.name for n in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level <= 1:
            if node.module:
                names.add(node.module)
            elif node.level == 1:
                names.update(n.name for n in node.names)
    return names


def connected_unit(paths: tuple[str, ...], inputs: dict[str, dict | None]) -> bool:
    """要求有一个入口沿静态导入能到达所有文件。证据缺失时保留原分工。"""
    files = {PurePosixPath(p).stem: p for p in paths}
    links = {}
    total = 0
    for name, path in files.items():
        snippet = inputs.get(path)
        if not snippet:
            return False
        total += len(snippet["excerpt"])
        if total > 4800 or (edges := _imports(snippet)) is None:
            return False
        links[name] = edges & files.keys()
    pending = set(files).difference(*links.values())
    if len(pending) != 1:
        return False
    seen = set()
    while pending:
        name = pending.pop()
        seen.add(name)
        pending.update(links[name] - seen)
    return seen == files.keys()
