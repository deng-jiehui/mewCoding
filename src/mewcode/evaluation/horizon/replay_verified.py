"""离线复判公开仓库结果。只还原本工具生成的精确补丁，不执行外来补丁命令。"""

from __future__ import annotations

import argparse
import io
import json
import re
import subprocess
from dataclasses import asdict
from pathlib import Path

from mewcode.evaluation.verified.cases import CASES, LONG, Case, validate_filename
from mewcode.evaluation.verified.driver import make_patch
from mewcode.evaluation.verified.grader import grade

from .accounting import TOKENS, collaboration, costs
from .scoring import InfrastructureError, resolve_image

_HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@\n")
_NO_NEWLINE = "\\ No newline at end of file\n"
_LOCKED = (
    "policy_version",
    "cases",
    "image",
    "evaluator_sha256",
    "model",
    "temperature",
    "max_calls",
    "task_calls",
    "worker_rounds",
    "timeout",
    "max_tokens",
    "context_window",
)


def _file(lines, source: bytes) -> bytes:
    original = source.decode("utf-8").splitlines(True)
    cursor, output = 0, []
    while lines and (match := _HUNK.fullmatch(lines[-1])):
        lines.pop()
        old, new = int(match[2] or 1), int(match[4] or 1)
        start = int(match[1]) - int(old > 0)
        if start < cursor or start > len(original):
            raise ValueError("补丁区间不合法")
        output.extend(original[cursor:start])
        cursor = start
        while old or new:
            if not lines or lines[-1][:1] not in ("+", "-", " "):
                raise ValueError("补丁被截断")
            item = lines.pop()
            line = item[1:]
            if lines and lines[-1] == _NO_NEWLINE:
                lines.pop()
                line = line.removesuffix("\n")
            if item[0] != "+":
                if not old or cursor >= len(original) or original[cursor] != line:
                    raise ValueError("补丁与固定提交的原文不匹配")
                cursor += 1
                old -= 1
            if item[0] != "-":
                if not new:
                    raise ValueError("补丁行数不匹配")
                output.append(line)
                new -= 1
    return "".join(output + original[cursor:]).encode()


def restore(base: dict[str, bytes], patch: str, *, source="django") -> dict[str, bytes]:
    """只在内存中按原位置处理，不模糊匹配，拒绝新建、重命名和修改测试。"""
    if not isinstance(patch, str) or len(patch) > 64_000_000:
        raise ValueError("补丁格式或大小不合法")
    lines = list(io.StringIO(patch))
    lines.reverse()
    changes = {}
    while lines:
        header = lines.pop()
        if not header.startswith("--- a/") or not lines:
            raise ValueError("缺少补丁文件头")
        name = header[6:].removesuffix("\n")
        validate_filename(name, writable=True, source=source)
        if (
            lines.pop() != f"+++ b/{name}\n"
            or name not in base
            or name in changes
            or len(changes) >= 50
        ):
            raise ValueError("补丁文件不符合任务约束")
        changes[name] = _file(lines, base[name])
        if len(changes[name]) > 1_000_000:
            raise ValueError("文件内容超出限制")
    if make_patch(base, changes) != patch:
        raise ValueError("重新生成的补丁与归档不一致")
    return changes


def _read(root: Path, filename: str) -> str:
    path = (root / filename).resolve(strict=True)
    if not path.is_relative_to(root):
        raise ValueError("归档路径越界")
    return path.read_bytes().decode("utf-8")


def metadata(root):
    manifest = json.loads(_read(root, "manifest.json"))
    pins = {
        "swe-verified-django-local-1": CASES,
        "swe-verified-django-local-2": CASES,
        "swe-verified-django-remote-2": CASES,
        "swe-verified-long-local-1": LONG,
        "swe-verified-django-remote-1": CASES,
        "swe-verified-long-remote-1": LONG,
    }.get(manifest.get("policy_version"))
    remote = "-remote-" in manifest.get("policy_version", "")
    # 早期仅支持本机的归档没有端点和重试字段。
    if not remote:
        manifest.setdefault("endpoint_type", "local")
        manifest.setdefault("connect_retries", 0)
    if (
        not pins
        or manifest.get("endpoint_type") != ("remote" if remote else "local")
        or type(manifest.get("connect_retries")) is not int
        or manifest["connect_retries"] not in range(3)
        or manifest.get("group") not in ("auto", "solo")
        or not manifest.get("cases")
        or any(k not in manifest for k in _LOCKED)
        or any(
            name not in pins or asdict(pins[name]) != pin
            for name, pin in manifest["cases"].items()
        )
    ):
        raise ValueError("评测版本或题目不符")
    return manifest


def replay(path: Path, data: Path):
    root = path.resolve(strict=True)
    manifest = metadata(root)
    rows = json.loads(_read(root, "results.json"))
    predictions = [
        json.loads(line)
        for line in _read(root, "predictions.jsonl").split("\n")
        if line.strip()
    ]
    names = list(manifest["cases"])
    if [r["case_id"] for r in rows] != names or [
        p["instance_id"] for p in predictions
    ] != names:
        raise ValueError("缺题、重复或提交顺序错误")
    calls = [c["number"] for row in rows for c in row["calls"]]
    if (
        len(calls) > manifest["max_calls"]
        or any(type(value) is not int for value in calls)
        or sorted(calls) != list(range(1, len(calls) + 1))
    ):
        raise ValueError("请求序号或预算不符")
    image = manifest["image"]
    if resolve_image(image) != image:
        raise ValueError("复判镜像必须与原批次一致")
    details = []
    team = collaboration(rows)
    for row, prediction in zip(rows, predictions, strict=True):
        name = row["case_id"]
        task = Case.load(data, name)
        patch = _read(root, f"{name}/model.patch")
        expected = row["score"]
        completed = row["stop_reason"] == "completed"
        if (
            row["group"] != manifest["group"]
            or row["case_sha256"] != task.pin.record
            or row["artifact_path"] != name
            or row["requests"] != len(row["calls"])
            or row["requests"] > manifest["task_calls"]
            or row["completed"] is not completed
            or expected is None
            or row["stop_reason"] == "unavailable"
            or prediction["model_patch"] != patch
            or prediction["model_name_or_path"] != manifest["model"]
            or row["accepted"] is not (completed and expected["resolved"])
        ):
            raise ValueError("不可判分或归档记录不一致")
        cost = costs(row, row["calls"])
        changes = restore(task.base, patch, source=task.source)
        if sorted(changes) != row["changed_files"]:
            raise ValueError("变更路径清单不符")
        score = grade(task, changes, image)
        differences = {
            key: {"recorded": expected.get(key), "replayed": score.get(key)}
            for key in sorted(set(expected) | set(score))
            if key not in expected or key not in score or expected[key] != score[key]
        }
        details.append(
            {
                "case_id": name,
                "identical": expected == score,
                "differences": differences,
                "stop_reason": row["stop_reason"],
                "accepted": completed and score["resolved"],
                "requests": row["requests"],
                "changed_files": sorted(changes),
                **cost,
                **score,
            }
        )
    return {
        "model": manifest["model"],
        "collaboration": team,
        "group": manifest["group"],
        "runtime_sha256": manifest["runtime_sha256"],
        "identical": all(r["identical"] for r in details),
        "requests": len(calls),
        "with_patch": sum(bool(r["changed_files"]) for r in details),
        "elapsed": (
            round(sum(r["elapsed"] for r in details), 2)
            if all(r["elapsed"] is not None for r in details)
            else None
        ),
        **{
            key: sum(r[key] for r in details)
            for key in (
                *TOKENS,
                "usage_missing",
                "resolved",
                "accepted",
                "fixed",
                "fail_to_pass",
                "preserved",
                "pass_to_pass",
                "missing",
            )
        },
        "cases": details,
    }


def compare(first: Path, second: Path, data: Path, *, cache=None):
    before = metadata(first.resolve(strict=True))
    after = metadata(second.resolve(strict=True))
    if any(
        before[k] != after[k] for k in (*_LOCKED, "endpoint_type", "connect_retries")
    ):
        raise ValueError("题目、模型、环境或运行参数不同")

    # 只在一次报告构建期间复用同一归档的结果，避免相邻版本共享的批次重复执行。
    def checked(path):
        if cache is None:
            return replay(path, data)
        key = (path, data)
        if key not in cache:
            cache[key] = replay(path, data)
        return cache[key]

    a, b = checked(first), checked(second)
    return {"identical": a["identical"] and b["identical"], "before": a, "after": b}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--compare", type=Path)
    args = parser.parse_args(argv)
    try:
        result = (
            compare(args.archive, args.compare, args.data)
            if args.compare
            else replay(args.archive, args.data)
        )
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        InfrastructureError,
        subprocess.SubprocessError,
    ) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["identical"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
