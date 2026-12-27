"""在不挂载宿主目录的禁网容器中运行提交，期望值只由宿主比较。"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from uuid import uuid4

from .suite import encode


class InfrastructureError(RuntimeError):
    """环境问题单列，不冒充模型答错。"""


def grader_input(files, checks):
    if not 1 <= len(files) <= 32 or any(
        not re.fullmatch(r"[a-zA-Z_]\w{0,63}\.py", name) or len(text.encode()) > 100_000
        for name, text in files.items()
    ):
        raise ValueError("仅接受受限的根目录 Python 源文件")
    return encode({"files": files, "inputs": [c.data for c in checks]})


_WORKER_PATH = re.compile(
    r'(?m)^([ \t]*File ")/work/tmp[a-z0-9_]{8}/(?=[A-Za-z_]\w{0,63}\.py", line [1-9]\d{0,6}\b)'
)


def _public_result(out):
    """只在错误回执中缩短容器随机目录。文件、行号和异常类型仍可供定位。"""
    if set(out) == {"error"} and isinstance(out["error"], str):
        return {"error": _WORKER_PATH.sub(r"\g<1>./", out["error"])}
    return out


def score(checks, outputs):
    if not isinstance(outputs, list) or len(checks) != len(outputs):
        raise ValueError("验收输出数量不符")
    rows = []
    for c, out in zip(checks, outputs):
        passed = (
            "value" in out
            and "error" not in out
            and encode(out["value"]) == encode(c.expected)
        )
        row = {"name": c.name, "public": c.public, "passed": passed}
        if not passed and c.public:
            row["detail"] = (
                f"输入 {encode(c.data)}，期望 {encode(c.expected)}，实际 {encode(_public_result(out))[:400]}"
            )
        rows.append(row)
    return rows


def verdict(reasons, checks):
    delivered = len(reasons) == 3 and all(r == "completed" for r in reasons)
    complete = all(r == "completed" for r in reasons) and bool(reasons)
    passed = bool(checks) and all(c["passed"] for c in checks)
    return {
        "completed": delivered,
        "execution_status": "completed"
        if complete and delivered
        else (
            "error"
            if any(r in {"error", "unavailable"} for r in reasons)
            else "interrupted"
        ),
        "checks_passed": passed if checks is not None else None,
        "accepted": delivered and passed if checks is not None else None,
    }


def final_verdict(stages):
    """最终检查全绿和按时完成每次交付是两个指标。"""
    reasons = [s["reason"] for s in stages]
    summary = verdict(reasons, stages[-1]["checks"])
    delivered = sum(
        1
        for s in stages
        if s["reason"] == "completed"
        and s["checks"]
        and all(c["passed"] for c in s["checks"])
    )
    if summary["accepted"] is None:
        summary["acceptance_status"] = "unavailable"
    summary["delivered_stages"] = delivered
    if summary["accepted"] is not None:
        summary["accepted"] = summary["accepted"] and delivered == 3
    return summary


# 所有用例均在新解释器执行。文件系统和输出大小有限制，判分不读取程序打印的“成功”声明。
_WORKER = """
import json, os, sys
sys.path.insert(0, os.getcwd())
from app import execute
value=execute(json.load(sys.stdin))
print(json.dumps(value, ensure_ascii=True, allow_nan=False))
"""
_BOOT = """
import json, sys, subprocess, tempfile
payload=json.load(sys.stdin)
results=[]
for item in payload["inputs"]:
    try:
        with tempfile.TemporaryDirectory(dir="/work") as project, \
             tempfile.TemporaryFile(dir="/work") as out, tempfile.TemporaryFile(dir="/work") as err:
            for name, data in payload["files"].items():
                with open(project+"/"+name,"x",encoding="utf-8") as f:
                    f.write(data)
            ret=subprocess.run([sys.executable, "-IB", "-c", WORKER], cwd=project, input=json.dumps(item).encode(), stdout=out, stderr=err, timeout=1.5, check=False)
            out.seek(0)
            err.seek(0)
            if ret.returncode!=0:
                result={"error":err.read(4096).decode("utf-8","replace")[-320:] or "运行失败"}
            else:
                data=out.read(65537)
                if len(data)>65536:
                    raise ValueError
                value=json.loads(data)
                json.dumps(value, allow_nan=False, ensure_ascii=False).encode()
                result={"value":value}
    except subprocess.TimeoutExpired:
        result={"error":"单例超时"}
    except (ValueError,RecursionError):
        result={"error":"未返回唯一的有限 JSON 结果或超过 64 KiB"}
    results.append(result)
print(json.dumps(results, allow_nan=False))
"""


def resolve_image(image: str) -> str:
    if not image or image.startswith("-"):
        raise ValueError("无效的本地镜像")
    try:
        result = subprocess.run(
            ["docker", "image", "inspect", image, "--format", "{{.Id}}"],
            timeout=12,
            capture_output=True,
            check=True,
            text=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise InfrastructureError(
            "请准备本地 Python 3.12 容器镜像并启动 Docker"
        ) from exc
    digest = result.stdout.strip()
    if not re.fullmatch("sha256:[0-9a-f]{64}", digest):
        raise InfrastructureError("镜像标识无效")
    return digest


def grade(files, checks, image: str):
    if any(len(v.encode()) > 100_000 for v in files.values()):
        return score(checks, [{"error": "单个源文件超过 100000 字节"}] * len(checks))
    payload = grader_input(files, checks)
    name = "mew-grade-" + uuid4().hex
    command = [
        "docker",
        "run",
        "--pull=never",
        "--rm",
        "--init",
        "-i",
        "--name",
        name,
        "--network=none",
        "--read-only",
        "--user=65534:65534",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--memory=192m",
        "--cpus=1",
        "--pids-limit=24",
        "--ulimit",
        "fsize=131072:131072",
        "--tmpfs",
        "/work:rw,nosuid,nodev,noexec,size=6m,mode=1777",
        "--workdir",
        "/work",
        "--entrypoint",
        "python",
        image,
        "-IB",
        "-c",
        "WORKER=" + repr(_WORKER) + "\n" + _BOOT,
    ]
    try:
        proc = subprocess.run(
            command,
            input=payload.encode(),
            capture_output=True,
            timeout=18 + len(checks) * 2,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        subprocess.run(
            ["docker", "stop", "--time", "1", name],
            capture_output=True,
            timeout=12,
            check=False,
        )
        raise InfrastructureError("评分容器超时") from exc
    except OSError as exc:
        raise InfrastructureError("无法启动评分容器") from exc
    if proc.returncode:
        raise InfrastructureError(
            f"评分容器退出 {proc.returncode} "
            + proc.stderr.decode("utf-8", "replace")[-220:]
        )
    try:
        return score(checks, json.loads(proc.stdout))
    except (ValueError, TypeError, RecursionError) as exc:
        raise InfrastructureError("判分程序没有返回有效结果") from exc


def snapshot(root: Path, project):
    return {name: (root / name).read_text("utf-8") for name in project.files}


def calibrate(project, image):
    checks = project.checks(3)
    empty = grade(project.files, checks, image)
    reference = grade({**project.files, **project.reference}, checks, image)
    old = len(project.legacy)
    if not all(row["passed"] for row in empty[:old]) or not all(
        row["passed"] for row in reference
    ):
        raise ValueError(
            f"{project.name} 校准失败，旧功能或参考实现未通过 {[(c['name'], c.get('detail', '')) for c in reference if not c['passed']]}"
        )
    for idx in range(1, 4):
        start = len(project.checks(idx - 1))
        end = len(project.checks(idx))
        if all(c["passed"] for c in empty[start:end] if not c["public"]):
            raise ValueError("未修改仓库也能通过此阶段全部隐藏用例")
    return {
        "case_id": project.name,
        "case_sha256": project.fingerprint,
        "total": len(checks),
        "legacy": old,
        "unmodified": sum(c["passed"] for c in empty),
        "reference": len(reference),
        "hidden": sum(not c.public for c in checks),
    }
