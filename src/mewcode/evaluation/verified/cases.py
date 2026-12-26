"""两个公开 Django 实例。数据、源码与依赖均固定哈希，不从受测工作区导入代码。"""

from __future__ import annotations

import hashlib
import io
import json
import re
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

from mewcode.evaluation.horizon.suite import encode


@dataclass(frozen=True)
class Pin:
    revision: str
    record: str
    archive: str
    tests: str


CASES = {
    "django__django-15268": Pin(
        "0ab58c120939093fea90822f376e1866fc714d1f",
        "ca8b6880f148bf519e8f9bcd62670529f026b75486d403aaf558ce4eb998cbb7",
        "a116e182761d3fc1b8e8276ade1f840326d9c64baa8928dc2fba4e695f853977",
        "migrations.test_autodetector",
    ),
    "django__django-16560": Pin(
        "51c9bb7cd16081133af4f0ab6d06572660309730",
        "1cb4eeb1d7bf16850523cd641f70042122633547021635006b51106e5209081c",
        "eaf42aec956e5244d8bc82dad062af6415fe536ab16b70a25f380fadf31c3269",
        "constraints.tests",
    ),
}
WHEELS = {
    "asgiref-3.8.1-py3-none-any.whl": "3e1e3ecc849832fe52ccf2cb6686b7a55f82bb1d6aee72a58826471390335e47",
    "pytz-2024.2-py2.py3-none-any.whl": "31c7c1817eb7fae7ca4b8c7ee50c72f93aa2dd863de768e1ef4245d426aa0725",
    "sqlparse-0.5.3-py3-none-any.whl": "cf2196ed3418f3ba5de6af7e82c694a9fbdbfecccdfc72e281548517081f16ca",
    "tzdata-2024.2-py2.py3-none-any.whl": "a48093786cdcde33cad18c2555e8532f34422074448fbc874186f0abd79565cd",
}


def verify(data: bytes, expected: str):
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("公开评测资源哈希不符")
    return data


def validate_filename(name: str, *, writable: bool):
    if (
        not isinstance(name, str)
        or not name
        or any(
            not part
            or part in {".", ".."}
            or part[-1] in " ."
            or re.search(r'[\\:"<>|?*\x00-\x1f]', part)
            or re.fullmatch(
                r"(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\..*)?", part, re.IGNORECASE
            )
            for part in name.split("/")
        )
    ):
        raise ValueError("需要合法的仓库内相对路径")
    if writable and not (name.startswith("django/") and name.endswith(".py")):
        raise ValueError("仅能修改已有 Django Python 源文件")


@dataclass
class Case:
    name: str
    pin: Pin
    record: dict
    base: dict[str, bytes]
    wheels: dict[str, bytes]

    @property
    def fix(self):
        return json.loads(self.record["FAIL_TO_PASS"])

    @property
    def keep(self):
        return json.loads(self.record["PASS_TO_PASS"])

    @classmethod
    def load(cls, root: Path, name: str):
        pin = CASES[name]
        record = json.loads((root / f"{name}.json").read_text("utf-8"))
        verify(encode(record).encode(), pin.record)
        archive = verify((root / f"{name}.tar.gz").read_bytes(), pin.archive)
        wheels = {
            k: verify((root / "deps" / k).read_bytes(), digest)
            for k, digest in WHEELS.items()
        }
        base = {}
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as bundle:
            for member in bundle:
                if not member.isfile():
                    continue
                path = member.name.removeprefix("django-" + pin.revision + "/")
                if path == member.name or ".." in path.split("/") or path in base:
                    raise ValueError("源码归档路径不符")
                base[path] = bundle.extractfile(member).read()
        return cls(name, pin, record, base, wheels)

    def overlay(self, kind: str):
        """只将固定题库补丁应用在最小副本。参考补丁仅用于环境校准。"""
        if kind not in {"test_patch", "patch"}:
            raise ValueError("未知补丁")
        patch = self.record[kind]
        verify(encode(self.record).encode(), self.pin.record)
        names = re.findall(r"^diff --git a/(\S+) b/\1$", patch, re.MULTILINE)
        if not names or len(names) != patch.count("diff --git "):
            raise ValueError("补丁包含不支持的文件操作")
        with tempfile.TemporaryDirectory(prefix="mew-public-") as directory:
            root = Path(directory)
            for name in names:
                validate_filename(name, writable=kind == "patch")
                if kind == "test_patch" and not name.startswith("tests/"):
                    raise ValueError("私有测试不得修改产品代码")
                dest = root / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(self.base[name])
            subprocess.run(
                [
                    "git",
                    "-c",
                    "core.autocrlf=false",
                    "apply",
                    "--whitespace=nowarn",
                    "-",
                ],
                input=patch.encode(),
                cwd=root,
                check=True,
                timeout=30,
                capture_output=True,
            )
            return {name: (root / name).read_bytes() for name in names}

    def populate(self, root: Path) -> set[str]:
        """提供原仓库的 Python、文档和配置文件，绝不放入测试补丁或答案。"""
        names = set()
        for name, data in self.base.items():
            if not name.endswith(
                (".py", ".rst", ".txt", ".md", ".toml", ".cfg", ".ini")
            ):
                continue
            try:
                validate_filename(name, writable=False)
            except ValueError:
                continue
            dest = root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as stream:
                stream.write(data)
            names.add(name)
        return names
