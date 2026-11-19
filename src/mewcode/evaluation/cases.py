"""注册现有题库和冻结执行所用的代码、题目及资源。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def load_cases(suite="v1", *, dataset_root=None):
    if suite == "swebench-lite":
        from .swebench import load_dataset

        return load_dataset(dataset_root or PROJECT_ROOT / ".mewcode/evaluation/datasets")
    from scripts.skill_eval_cases import load_cases as load

    return load(suite=suite)


def list_suites(*, dataset_root=None) -> list[dict]:
    suites = [
        {
            "suite_id": suite,
            "cases": [
                {
                    "case_id": c.case_id,
                    "skill": c.skill,
                    "split": c.split,
                    "difficulty": c.difficulty,
                    "revision": c.sha256,
                    "prompt": c.user_prompt(),
                    "allowed_changes": c.allowed_changes,
                    "files": c.files,
                    **({"source": c.judge} if c.suite == "swebench-lite" else {}),
                }
                for c in load_cases(suite, dataset_root=dataset_root)
            ],
        }
        for suite in ("v1", "v2", "iteration", "swebench-lite")
    ]
    root = Path(dataset_root or PROJECT_ROOT / ".mewcode/evaluation/datasets")
    verification = root / "swebench-lite/verification.json"
    if verification.is_file():
        suites[-1]["verification"] = json.loads(
            verification.read_text(encoding="utf-8"),
        )
    return suites


def freeze_sources(directory: Path) -> dict:
    """把未提交内容也复制下来，工作区后续修改不影响已冻结实验。"""
    files = {}
    for folder in ("src/mewcode", "scripts", "tests/fixtures/skills/evals"):
        for source in sorted((PROJECT_ROOT / folder).rglob("*")):
            if (
                not source.is_file()
                or source.is_symlink()
                or "__pycache__" in source.parts
            ):
                continue
            relative = source.relative_to(PROJECT_ROOT)
            target = directory / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            data = source.read_bytes()
            target.write_bytes(data)
            files[relative.as_posix()] = hashlib.sha256(data).hexdigest()
    return {"files": files, "root": str(directory)}


def case_data(case) -> dict:
    return asdict(case)
