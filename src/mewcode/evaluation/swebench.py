"""SWE-bench 公开任务、私有评分资产及官方报告映射。"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path

from .model import SkillEvalCase

DATASET = "SWE-bench/SWE-bench_Lite"
HARNESS = "5.0.2"


def write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                    encoding="utf-8")


def install_dataset(
    root: Path, rows: list[dict], *, revision: str, split: str,
    source_url: str, source_sha256: str, images: dict,
) -> dict:
    """本地装配，不把参考补丁或后续讨论转成公开任务。"""
    destination = Path(root) / "swebench-lite"
    if (destination / "manifest.json").exists():
        raise ValueError("数据集已装配；请使用新目录，避免改写已冻结来源")
    cases = []
    for row in rows:
        ident = row["instance_id"]
        if not re.fullmatch(r"[A-Za-z0-9_.-]+__[A-Za-z0-9_.-]+", ident):
            raise ValueError("非法 SWE-bench instance_id")
        image = images[ident]
        public = {
            "dataset": DATASET, "dataset_revision": revision,
            "dataset_split": split, "repo": row["repo"],
            "base_commit": row["base_commit"], "harness_version": HARNESS,
            "image": image, "source_family": "swebench:" + ident,
            "grading_sha256": hashlib.sha256(
                json.dumps(row, sort_keys=True).encode()
            ).hexdigest(),
        }
        fingerprint = hashlib.sha256(json.dumps(
            {**public, "prompt": row["problem_statement"]}, sort_keys=True,
        ).encode()).hexdigest()
        cases.append({
            "case_id": ident, "skill": "regression-fix",
            "split": "development" if split == "dev" else "held_out",
            "prompt": row["problem_statement"], "files": {},
            "allowed_changes": ["**"], "judge": public,
            "sha256": fingerprint, "suite": "swebench-lite",
            "difficulty": row.get("difficulty") or "官方未标注",
        })
        write_json(destination / "grading" / (ident + ".json"), row)
    manifest = {
        "dataset": DATASET, "revision": revision, "split": split,
        "source_url": source_url, "source_sha256": source_sha256,
        "harness_version": HARNESS, "cases": cases,
    }
    write_json(destination / "manifest.json", manifest)
    return manifest


def load_dataset(root: Path) -> list[SkillEvalCase]:
    path = Path(root) / "swebench-lite/manifest.json"
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return [SkillEvalCase(**{
        **row, "allowed_changes": tuple(row["allowed_changes"]),
    }) for row in data["cases"]]


def freeze_grading(root: Path, destination: Path, cases):
    for case in cases:
        source = Path(root) / "swebench-lite/grading" / (case.case_id + ".json")
        data = json.loads(source.read_text(encoding="utf-8"))
        actual = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        if actual != case.judge["grading_sha256"]:
            raise ValueError("评分资产与题目修订不一致")
        destination.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination / source.name)


def official_score(report: dict, instance_id: str) -> dict:
    detail = report.get(instance_id, {})
    resolved = detail.get("resolved")
    if (not isinstance(resolved, bool) or detail.get("infra_failure")
            or not detail.get("tests_status")):
        return {"behavior_passed": None, "checks": [],
                "judge_error": "官方评分未生成有效报告", "official": report}
    checks = []
    for group, statuses in detail.get("tests_status", {}).items():
        for state, tests in statuses.items():
            if state not in {"success", "failure"}:
                continue
            checks.extend({"name": test, "group": group,
                           "passed": state == "success"} for test in tests)
    return {"behavior_passed": resolved, "checks": checks, "official": report,
            "scorer": "swebench==" + HARNESS}


def calibration_status(gold: dict, negative: dict) -> str:
    """正例必须通过，负例必须实际判定未通过，环境未知不能替代负例。"""
    passed = (gold.get("behavior_passed") is True
              and negative.get("behavior_passed") is False
              and not gold.get("judge_error") and not negative.get("judge_error"))
    return "passed" if passed else "invalid"
