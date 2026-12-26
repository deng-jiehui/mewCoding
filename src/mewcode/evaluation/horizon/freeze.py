"""将指定版本的运行时代码与当前评测器放进独立目录，不修改原工作树。"""

from __future__ import annotations

import argparse
import hashlib
import io
import re
import subprocess
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

_SUITES = ("evaluation/horizon/", "evaluation/verified/")
_HERE = Path(__file__).resolve().parent


def endpoint_type(url: str) -> str:
    loc = urlsplit(url)
    if loc.hostname in {"127.0.0.1", "::1", "localhost"} and loc.scheme in {
        "http",
        "https",
    }:
        return "local"
    return "remote"


def _fingerprint(entries):
    digest = hashlib.sha256()
    for name, body in sorted(entries):
        digest.update(name.encode() + b"\0")
        digest.update(hashlib.sha256(body.replace(b"\r\n", b"\n")).digest())
    return digest.hexdigest()


def runtime_digest(package: Path | None = None) -> str:
    root = package or _HERE.parents[1]
    return _fingerprint(
        (p.relative_to(root).as_posix(), p.read_bytes())
        for p in root.rglob("*")
        if p.suffix in {".py", ".md"}
        and not p.relative_to(root).as_posix().startswith(_SUITES)
    )


def evaluator_digest() -> str:
    # 只记录模型、工具和评分协议。每个问题另有独立的输入、参考实现和验收摘要。
    return _fingerprint(
        (name, (_HERE / name).read_bytes())
        for name in ("runner.py", "scoring.py", "suite.py")
    )


def materialize(data: bytes, target: Path):
    target.mkdir(parents=True, exist_ok=False)
    package = target / "mewcode"
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for entry in archive.infolist():
            path = PurePosixPath(entry.filename)
            if entry.is_dir():
                continue
            if (
                path.parts[:2] != ("src", "mewcode")
                or ".." in path.parts
                or ":" in entry.filename
                or "\\" in entry.filename
            ):
                raise ValueError("非法源码归档路径")
            rel = path.relative_to("src/mewcode")
            if rel.as_posix().startswith(_SUITES):
                continue
            dest = package / rel
            dest.parent.mkdir(exist_ok=True, parents=True)
            with dest.open("xb") as stream:
                stream.write(archive.read(entry))
    if (
        not (package / "agent/loop.py").is_file()
        or not (package / "__init__.py").is_file()
    ):
        raise ValueError("此版本缺少可执行的 AgentLoop")
    for suite in _SUITES:
        parent = _HERE.parents[1] / suite
        for path in parent.rglob("*.py"):
            dest = package / suite / path.relative_to(parent)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(path.read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision", help="当前仓库中已信任的提交")
    parser.add_argument("output", type=Path, help="全新 PYTHONPATH 目录")
    args = parser.parse_args()
    commit = subprocess.check_output(
        [
            "git",
            "rev-parse",
            "--verify",
            "--end-of-options",
            args.revision + "^{commit}",
        ],
        text=True,
    ).strip()
    if not re.fullmatch("[0-9a-f]{40,64}", commit):
        raise ValueError("提交标识无效")
    data = subprocess.check_output(
        ["git", "archive", "--format=zip", commit, "src/mewcode"]
    )
    materialize(data, args.output)
    print(commit, runtime_digest(args.output / "mewcode"), evaluator_digest())


if __name__ == "__main__":
    main()
