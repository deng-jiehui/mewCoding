"""有限采集当前任务的项目事实，不识别解释器、不推断命令、不读取配置正文。"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess


MAX_CHANGES = 30
MAX_CONFIGS = 12
MAX_CONFIG_DIRS = 5
GIT_TIMEOUT = 2
CONFIG_NAMES = (
    "pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini",
    "package.json", "pnpm-workspace.yaml", "go.mod", "go.work",
    "pom.xml", "build.gradle", "build.gradle.kts", "Cargo.toml",
    "CMakeLists.txt", "Makefile",
)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    environment = dict(
        os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0",
    )
    return subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True,
        timeout=GIT_TIMEOUT, check=False, env=environment,
    )


def _changes(data: bytes) -> tuple[list[dict], bool]:
    """解析 NUL 分隔的文件名；重命名的第二个路径不能被误当作新条目。"""
    records = data.decode("utf-8", errors="replace").split("\0")
    entries = []
    index = 0
    while index < len(records):
        record = records[index]
        index += 1
        if not record:
            continue
        if len(entries) == MAX_CHANGES:
            return entries, True
        entry = {"status": record[:2], "path": record[3:]}
        if any(c in record[:2] for c in "RC") and index < len(records):
            entry["previous_path"] = records[index]
            index += 1
        entries.append(entry)
    return entries, False


def collect_context(cwd: Path) -> dict:
    """cwd 为已知执行目录，仅返回缺少的项目事实与采集限制。"""
    cwd = Path(cwd).resolve()
    result = {
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "repository": {
            "status": "unavailable", "source": "git rev-parse --show-toplevel",
        },
        "changes": {
            "status": "unavailable", "source": "git status --porcelain=v1 -z",
            "entries": [], "truncated": False,
        },
        "configs": {
            "source": "仅检查任务目录及仓库内有限父目录的已知配置文件名",
            "relative_to": "execution_directory", "paths": [],
            "truncated": False,
        },
        "errors": [],
    }
    root = None
    try:
        found = _git(cwd, "rev-parse", "--show-toplevel")
        if found.returncode == 0:
            root = Path(found.stdout.decode("utf-8").strip()).resolve()
            result["repository"]["status"] = "available"
            result["repository"]["root_is_execution_directory"] = root == cwd
            if root != cwd:
                result["repository"]["root"] = str(root)
            result["configs"]["relative_to"] = "repository_root"
            changes = _git(
                root, "status", "--porcelain=v1", "-z",
                "--untracked-files=normal", "--ignore-submodules=all",
            )
            if changes.returncode == 0:
                entries, truncated = _changes(changes.stdout)
                result["changes"].update(
                    status="available", entries=entries, truncated=truncated,
                    relative_to="repository_root",
                    note="未跟踪目录可能仅列目录名；未展开子模块，不代表完整文件清单",
                )
            else:
                result["errors"].append({
                    "stage": "changes", "reason": "Git 状态查询失败",
                })
        elif b"not a git repository" in found.stderr.lower():
            result["repository"]["status"] = "not_repository"
        else:
            result["errors"].append({
                "stage": "repository", "reason": "Git 仓库查询失败",
            })
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        result["errors"].append({"stage": "git", "reason": "Git 不可用或查询超时"})

    # 非 Git 或仓库信息不可用时，只检查执行目录，避免读入无关父项目。
    anchor = root or cwd
    directory = cwd
    for depth in range(MAX_CONFIG_DIRS):
        for name in CONFIG_NAMES:
            path = directory / name
            try:
                if path.is_file():
                    if len(result["configs"]["paths"]) == MAX_CONFIGS:
                        result["configs"]["truncated"] = True
                        return result
                    relative = path.relative_to(anchor).as_posix()
                    result["configs"]["paths"].append(relative)
            except (OSError, ValueError):
                result["errors"].append({
                    "stage": "configs", "reason": "配置位置检查失败",
                })
        if directory == anchor or not directory.is_relative_to(anchor):
            break
        if depth + 1 == MAX_CONFIG_DIRS:
            result["configs"]["truncated"] = True
        directory = directory.parent
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cwd", type=Path, default=Path.cwd())
    arguments = parser.parse_args()
    print(json.dumps(collect_context(arguments.cwd), ensure_ascii=False))


if __name__ == "__main__":
    main()
