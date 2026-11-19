"""有限采集诊断线索；不执行候选解释器，不读配置正文或输出代理值。"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess


MAX_CONFIG_DIRS = 5
MAX_CONFIGS = 12
MAX_CANDIDATES = 6
CONFIG_NAMES = (
    "pyproject.toml", "requirements.txt", "requirements-dev.txt",
    "setup.cfg", "setup.py", "uv.lock", "poetry.lock", "Pipfile",
    "Pipfile.lock", "environment.yml", "environment.yaml",
    "package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock",
    "go.mod", "go.work", "pom.xml", "build.gradle", "build.gradle.kts",
    "Cargo.toml", "Cargo.lock", "Gemfile", "composer.json",
)
LOCAL_PYTHONS = (
    ".venv/Scripts/python.exe", ".venv/bin/python",
    "venv/Scripts/python.exe", "venv/bin/python",
)
LAUNCHERS = ("python", "python3", "node", "java", "go", "ruby", "php")
PROXY_KEYS = {
    "http": ("HTTP_PROXY", "http_proxy"),
    "https": ("HTTPS_PROXY", "https_proxy"),
    "all": ("ALL_PROXY", "all_proxy"),
    "no_proxy": ("NO_PROXY", "no_proxy"),
}


def _repository(cwd: Path, result: dict) -> Path | None:
    """仅查询仓库边界，不能查询时退回当前目录，不展开无关父项目。"""
    try:
        found = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--show-toplevel"],
            capture_output=True, check=False, timeout=2,
            env=dict(
                os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0",
            ),
        )
        if found.returncode == 0:
            root = Path(found.stdout.decode("utf-8").strip()).resolve()
            if cwd.is_relative_to(root):
                result["repository"].update(
                    status="available",
                    root_is_execution_directory=root == cwd,
                )
                if root != cwd:
                    result["repository"]["root"] = str(root)
                return root
        elif b"not a git repository" in found.stderr.lower():
            result["repository"]["status"] = "not_repository"
            return None
    except (OSError, subprocess.TimeoutExpired, UnicodeError, RuntimeError):
        pass
    result["errors"].append({
        "stage": "repository", "reason": "仓库查询不可用，仅检查当前目录",
    })
    return None


def collect_context(cwd: Path) -> dict:
    """返回激活时的有限线索；未知的失败环境保持未知。"""
    cwd = Path(cwd).resolve()
    result = {
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "repository": {
            "status": "unavailable", "source": "git rev-parse --show-toplevel",
        },
        "failure_context": {
            "status": "not_provided",
            "note": (
                "脚本未接收失败命令、原执行目录与证据引用；"
                "请复用会话原记录，不代表原记录不存在"
            ),
        },
        "interpreters": {
            "status": "unverified", "actual": None,
            "candidates": [], "truncated": False,
            "note": (
                "仅检查项目内已知路径和继承的 PATH；"
                "候选未经执行，不代表失败命令的实际环境"
            ),
        },
        "configs": {
            "status": "not_found", "paths": [], "truncated": False,
            "relative_to": "execution_directory",
            "source": "仓库内最多 5 层目录（含当前目录）的固定文件名，不读取正文",
        },
        "proxy": {
            "source": "准备进程继承的环境变量，仅检查非空状态",
            "configured": {
                name: any(bool(os.environ.get(key)) for key in keys)
                for name, keys in PROXY_KEYS.items()
            },
            "note": "未读取系统或应用代理，不代表失败请求采用了该代理",
        },
        "errors": [],
    }
    root = _repository(cwd, result)
    anchor = root or cwd
    configs = result["configs"]
    if root is not None:
        configs["relative_to"] = "repository_root"
    candidates = result["interpreters"]
    seen = set()

    def candidate(path: Path, launcher: str, source: str) -> None:
        value = str(path.absolute())
        if value in seen:
            return
        seen.add(value)
        if len(candidates["candidates"]) == MAX_CANDIDATES:
            candidates["truncated"] = True
            return
        candidates["candidates"].append({
            "path": value, "launcher": launcher, "source": source,
        })

    directory = cwd
    for depth in range(MAX_CONFIG_DIRS):
        for name in CONFIG_NAMES:
            try:
                path = directory / name
                if path.is_file():
                    if len(configs["paths"]) == MAX_CONFIGS:
                        configs["truncated"] = True
                        break
                    relative = path.relative_to(anchor).as_posix()
                    configs["paths"].append(relative)
            except OSError:
                result["errors"].append({
                    "stage": "configs", "reason": "配置位置检查失败",
                })
        for name in LOCAL_PYTHONS:
            try:
                path = directory / name
                if path.is_file():
                    candidate(path, "python", "project")
            except OSError:
                result["errors"].append({
                    "stage": "interpreters", "reason": "项目候选路径检查失败",
                })
        if directory == anchor:
            break
        if depth + 1 == MAX_CONFIG_DIRS:
            configs["truncated"] = True
            candidates["truncated"] = True
        directory = directory.parent

    for name in LAUNCHERS:
        try:
            path = shutil.which(name)
            if path:
                candidate(Path(path), name, "PATH")
        except OSError:
            result["errors"].append({
                "stage": "interpreters", "reason": "PATH 候选检查失败",
            })
    if any(error["stage"] == "configs" for error in result["errors"]):
        configs["status"] = "partial" if configs["paths"] else "unavailable"
    elif configs["paths"]:
        configs["status"] = "available"
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cwd", type=Path, default=Path.cwd())
    arguments = parser.parse_args()
    print(json.dumps(collect_context(arguments.cwd), ensure_ascii=False))


if __name__ == "__main__":
    main()
