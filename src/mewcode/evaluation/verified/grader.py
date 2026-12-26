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
sys.argv=["tests/runtests.py","--verbosity=2","--parallel=1","--noinput",sys.argv[1]]
runpy.run_path("tests/runtests.py",run_name="__main__")
"""
_METHOD = re.compile(r"^(test\w*) \(([\w.]+)\)(.*)$")
_RESULT = re.compile(
    r"^(.*?) \.\.\. (ok|FAIL|ERROR|skipped|expected failure|unexpected success)(?: .*)?$"
)


def parse(text: str):
    """兼容新旧 unittest 的方法名及首行说明用作测试标识的情况。"""
    found = {}
    pending = []
    for line in text.splitlines():
        m = _METHOD.fullmatch(line)
        if m:
            func, location, _ = m.groups()
            pending = [
                f"{func} ({location})",
                f"{func} ({location.removesuffix('.' + func)})",
            ]
        if not pending:
            continue
        match = _RESULT.fullmatch(line)
        if match:
            label, status = match.groups()
            if not m and label.strip():
                pending.append(label.strip())
            for alias in pending:
                if alias not in found or found[alias] == "ok":
                    found[alias] = status
            pending = []
    return found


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


def execute(task: Case, changes, image: str, visible: bool):
    extended = isinstance(task.pin, LongPin)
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
        task.pin.python if extended else task.pin.tests,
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


def grade(task: Case, changes: dict[str, bytes], image: str, *, visible=False):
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
