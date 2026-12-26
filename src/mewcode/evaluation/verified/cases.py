"""公开 Django 与超过四小时的真实长任务。数据、源码与依赖均固定哈希，不从受测工作区导入代码。"""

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


@dataclass(frozen=True)
class LongPin(Pin):
    repo: str
    python: str


# 固定数据版中所有难度标为 >4 hours 的实例，按标识排序，事前不按解题结果筛选。
LONG = {
    "pydata__xarray-6992": LongPin(
        "45c0a114e2b7b27b83c9618bc05b36afac82183c",
        "b2929496bc01afda4604941fb957f49b6cf64e0a8184e78c2b1bf993f3a8a6ac",
        "0f084f82da20e914b179eb79fce7959f85a541315e682e14dc6829f0be859232",
        "xarray/tests/test_dataarray.py xarray/tests/test_dataset.py xarray/tests/test_groupby.py",
        "pydata/xarray",
        "3.10",
    ),
    "sphinx-doc__sphinx-7590": LongPin(
        "2e506c5ab457cba743bb47eb5b8c8eb9dd51d23d",
        "67e484d727432d1521dca8bb836da84b9bdc25c19e56c151d963c67237853556",
        "6396e7853ca44fbeda6dd5faffcda82ee327f86f6f4e7ad33acb5e7cf7920d7e",
        "tests/test_domain_cpp.py",
        "sphinx-doc/sphinx",
        "3.9",
    ),
    "sympy__sympy-13878": LongPin(
        "7b127bdf71a36d85216315f80c1b54d22b060818",
        "5e601c8f65c57a58a5dc6e1fac80536e66a5c619aa5bd67138052f7facfddae4",
        "7eff2c58e95b5580c6ae8c4c1fbd0f6dd59cc65888b205a1e0e8f77d970d71b2",
        "sympy/stats/tests/test_continuous_rv.py",
        "sympy/sympy",
        "3.9",
    ),
}

ALL_CASES = {**CASES, **LONG}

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


def validate_filename(name: str, *, writable: bool, source: str = "django"):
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
    if not writable:
        return
    leaf = name.rsplit("/", 1)[-1].casefold()
    if (
        not name.startswith(source + "/")
        or not name.endswith(".py")
        or any(p.casefold() in {"tests", "test", "_tests"} for p in name.split("/"))
        or leaf in {"conftest.py", "tests.py", "test.py"}
        or leaf.startswith("test_")
        or leaf.endswith("_test.py")
    ):
        raise ValueError("仅能修改任务指定包内的非测试 Python 文件")


@dataclass
class Case:
    name: str
    pin: Pin
    record: dict
    base: dict[str, bytes]
    wheels: dict[str, bytes]

    @property
    def source(self) -> str:
        return (
            self.pin.repo.split("/")[1] if isinstance(self.pin, LongPin) else "django"
        )

    @property
    def fix(self):
        return json.loads(self.record["FAIL_TO_PASS"])

    @property
    def keep(self):
        return json.loads(self.record["PASS_TO_PASS"])

    @classmethod
    def load(cls, root: Path, name: str):
        pin = ALL_CASES[name]
        record = json.loads((root / f"{name}.json").read_text("utf-8"))
        verify(encode(record).encode(), pin.record)
        archive = verify((root / f"{name}.tar.gz").read_bytes(), pin.archive)
        long = isinstance(pin, LongPin)
        if long and (
            record["repo"] != pin.repo
            or record["base_commit"] != pin.revision
            or record["difficulty"] != ">4 hours"
        ):
            raise ValueError("长任务仓库版本不符")
        wheels = (
            {}
            if long
            else {
                k: verify((root / "deps" / k).read_bytes(), digest)
                for k, digest in WHEELS.items()
            }
        )
        package = pin.repo.split("/")[1] if long else "django"
        base = {}
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as bundle:
            for member in bundle:
                if not member.isfile():
                    continue
                path = member.name.removeprefix(package + "-" + pin.revision + "/")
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
                validate_filename(name, writable=kind == "patch", source=self.source)
                if kind == "test_patch":
                    expected = (
                        self.pin.tests.split()
                        if isinstance(self.pin, LongPin)
                        else None
                    )
                    if not (
                        name in expected if expected else name.startswith("tests/")
                    ):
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
