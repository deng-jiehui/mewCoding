"""在禁网容器里执行仓库原生测试。这里不使用 SWE-bench 官方镜像。"""

from __future__ import annotations

import io
import re
import subprocess
import tarfile
from uuid import uuid4

from mewcode.evaluation.horizon.scoring import InfrastructureError

from . import pytest_results
from .cases import Case, LongPin, validate_filename

_BOOT = """
import glob, os, runpy, sys, tarfile
with tarfile.open(fileobj=sys.stdin.buffer,mode="r|") as data:
    data.extractall("/work", filter="data")
sys.path[:0] = ["/work", "/work/tests"] + sorted(glob.glob("/work/deps/*.whl"))
sys.argv=["tests/runtests.py","--verbosity=2","--parallel=1","--noinput",*sys.argv[1:]]
runpy.run_path("tests/runtests.py",run_name="__main__")
"""
_METHOD = re.compile(r"^(test\w*) \(([\w.]+)\)(.*)$")
_RESULT = re.compile(
    r"^(.*?) \.\.\. (ok|FAIL|ERROR|skipped|expected failure|unexpected success)(?: .*)?$"
)


def _records(text: str):
    """保留真实方法标识和各版 unittest 的名称，同一说明可能对应多个方法。"""
    pending = []
    for line in text.splitlines():
        m = _METHOD.fullmatch(line)
        if m:
            func, location, _ = m.groups()
            owner = location.removesuffix("." + func)
            pending = [f"{func} ({location})", f"{func} ({owner})"]
            method = f"{owner}.{func}"
        if pending and (match := _RESULT.fullmatch(line)):
            label, status = match.groups()
            if not m and label.strip():
                pending.append(label.strip())
            yield method, pending, status
            pending = []


def parse(text: str):
    """有多个同名结果时保留第一个失败，不让后续通过将其覆盖。"""
    found = {}
    for _, aliases, status in _records(text):
        for alias in aliases:
            if alias not in found or found[alias] == "ok":
                found[alias] = status
    return found


def _check_methods(task: Case, methods: tuple[str, ...]):
    prefix = re.escape(task.pin.tests) + r"\.[a-zA-Z_]\w*\.test\w*"
    if (
        not methods
        or len(methods) != len(set(methods))
        or not all(re.fullmatch(prefix, m, flags=re.ASCII) for m in methods)
    ):
        raise ValueError("回归用例须是指定模块内的不重复测试方法")


def public_methods(task: Case, image: str) -> tuple[str, ...]:
    """先在未修改的原仓库定位 PASS_TO_PASS。不能用候选补丁的结果筛选。"""
    if isinstance(task.pin, LongPin):
        raise TypeError("仅用于 Django")
    code, log = execute(task, {}, image, True)
    keep = set(task.keep)
    seen, selected = set(), set()
    valid = code == 0 and bool(re.search(r"^OK(?:$| \()", log, re.MULTILINE))
    for method, aliases, status in _records(log):
        if matched := keep.intersection(aliases):
            valid = valid and status == "ok" and method not in selected
            seen.update(matched)
            selected.add(method)
    if not valid or not selected or seen != keep:
        raise InfrastructureError("原仓库的可见回归用例缺失或失败")
    methods = tuple(sorted(selected))
    try:
        _check_methods(task, methods)
    except ValueError as error:
        raise InfrastructureError("原仓库测试名称与固定模块不一致") from error
    return methods


def payload(task: Case, changes: dict[str, bytes], visible: bool):
    if len(changes) > 50:
        raise ValueError("变更数量超限")
    for name, data in changes.items():
        validate_filename(name, writable=True, source=task.source)
        if (
            name not in task.base
            or not isinstance(data, bytes)
            or len(data) > 1_000_000
        ):
            raise ValueError("变更不符合任务边界")
    files = {**task.base, **changes}
    if not visible:
        files.update(task.overlay("test_patch"))
    files.update({f"deps/{name}": data for name, data in task.wheels.items()})
    if isinstance(task.pin, LongPin):
        if "selected.json" in files:
            raise ValueError("测试列表与仓库文件重名")
        files["selected.json"] = pytest_results.selection(task, visible)
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return raw.getvalue()


def execute(task: Case, changes, image: str, visible: bool, *, methods=None):
    extended = isinstance(task.pin, LongPin)
    if methods is not None:
        if extended or not visible:
            raise ValueError("仅 Django 可见检查允许选择测试方法")
        _check_methods(task, methods)
    name = "mew-verified-" + uuid4().hex
    cmd = [
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "-i",
        "--init",
        "--name",
        name,
        "--network=none",
        "--read-only",
        "--user=65534:65534",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--memory=1600m" if extended else "--memory=768m",
        "--pids-limit=64",
        "--cpus=2",
        "--ulimit",
        "fsize=4194304:4194304",
        "--tmpfs",
        "/work:rw,nodev,nosuid,noexec,mode=1777,size=160m",
        "--tmpfs",
        "/tmp:rw,nodev,nosuid,noexec,mode=1777,size=32m",
        "--workdir",
        "/work",
        *(
            [
                "-e",
                "HOME=/tmp",
                "-e",
                "OPENBLAS_NUM_THREADS=1",
                "-e",
                "OMP_NUM_THREADS=1",
            ]
            if extended
            else []
        ),
        *(["-e", "PYTHONHASHSEED=0"] if extended else []),
        "--entrypoint",
        "python",
        image,
        "-sB" if extended else "-IB",
        "-c",
        pytest_results.BOOT if extended else _BOOT,
        *((task.pin.python,) if extended else (methods or (task.pin.tests,))),
        *(
            [str(pytest_results.ITEM_SECONDS if task.source == "sympy" else 0)]
            if extended
            else []
        ),
    ]
    body = payload(task, changes, visible)
    try:
        run = subprocess.run(
            cmd,
            input=body,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=300 if extended else 120,
            check=False,
        )
    except subprocess.TimeoutExpired:
        subprocess.run(
            ["docker", "stop", "--time", "1", name],
            timeout=15,
            capture_output=True,
            check=False,
        )
        return 124, "测试超时"
    if run.returncode in {106, 125, 126, 127}:
        raise InfrastructureError("测试容器不可用或 Python 版本不匹配")
    return run.returncode, run.stdout.decode("utf-8", "replace")


def grade(
    task: Case, changes: dict[str, bytes], image: str, *, visible=False, methods=None
):
    if methods is not None:
        if isinstance(task.pin, LongPin) or not visible:
            raise ValueError("正式判分必须运行全部目标")
        _check_methods(task, methods)
        code, output = execute(task, changes, image, visible, methods=methods)
    else:
        code, output = execute(task, changes, image, visible)
    if isinstance(task.pin, LongPin):
        results, output = pytest_results.parse_report(output)
        expected = pytest_results.expected(task, visible)
        ok = code == 0 and all(results.get(t) == "ok" for t in expected)
    else:
        results = parse(output)
        ok = (
            code == 0
            and bool(re.search(r"^OK(?:$| \()", output, re.MULTILINE))
            and bool(results)
        )
    if visible:
        if methods is not None:
            statuses = {m: [] for m in methods}
            for name, _, status in _records(output):
                if name in statuses:
                    statuses[name].append(status)
            ok = ok and all(states == ["ok"] for states in statuses.values())
        return {"ok": ok, "log": output[-2200:]}
    fixed = sum(results.get(t) == "ok" for t in task.fix)
    preserved = sum(results.get(t) == "ok" for t in task.keep)
    details = {}
    if isinstance(task.pin, LongPin):
        ordered = task.fix + task.keep
        details = {
            "timed_out": [t for t in ordered if results.get(t) == "timeout"],
            "failed_tests": [t for t in ordered if results.get(t) != "ok"],
            "invalid_tests": [t for t in ordered if results.get(t) == "invalid"],
        }
    return {
        **details,
        "fixed": fixed,
        "preserved": preserved,
        "exit_code": code,
        "missing": sum(t not in results for t in task.fix + task.keep),
        "fail_to_pass": len(task.fix),
        "pass_to_pass": len(task.keep),
        "resolved": ok and fixed == len(task.fix) and preserved == len(task.keep),
    }
