"""Skill 评测固定样例、独立仓库和外部判定；不属于生产运行时。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/skills/evals"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")


from mewcode.evaluation.model import SkillEvalCase


def load_cases(
    split: str | None = None, *, suite: str = "v1",
) -> tuple[SkillEvalCase, ...]:
    if suite == "iteration":
        from scripts.skill_iteration_cases import load_iteration_cases

        return load_iteration_cases(split)
    if suite == "v2":
        from scripts.skill_eval_v2 import load_v2_cases

        return load_v2_cases(split)
    if suite != "v1":
        raise ValueError("未知题目版本")
    rows = json.loads((FIXTURES / "cases.json").read_text(encoding="utf-8"))
    oracle_hash = digest((FIXTURES / "repair_oracle.py").read_bytes())
    cases = []
    seen = set()
    for row in rows:
        ident = row["case_id"]
        if not re.fullmatch(r"[a-z][a-z0-9-]+", ident) or ident in seen:
            raise ValueError("样例 ID 非法或重复")
        seen.add(ident)
        if row["split"] not in {"development", "validation"}:
            raise ValueError("样例划分非法")
        if row["skill"] not in {"regression-fix", "failure-triage"}:
            raise ValueError("样例 Skill 非法")
        for name in [*row["files"], *row["allowed_changes"]]:
            path = Path(name)
            if (path.is_absolute() or ".." in path.parts or ":" in name
                    or "\\" in name or path.parts[0] in {".git", ".mewcode"}):
                raise ValueError("样例路径必须位于任务目录")
        frozen = json.dumps([row, oracle_hash], sort_keys=True,
                            ensure_ascii=False).encode("utf-8")
        case = SkillEvalCase(
            **{**row, "allowed_changes": tuple(row["allowed_changes"])},
            sha256=digest(frozen),
        )
        if split is None or case.split == split:
            cases.append(case)
    return tuple(cases)


def load_triggers() -> list[dict]:
    rows = json.loads(
        (FIXTURES / "triggers.json").read_text(encoding="utf-8"),
    )
    seen = set()
    known = {"regression-fix", "failure-triage"}
    for row in rows:
        required, allowed, forbidden = (
            set(row[key]) for key in ("required", "allowed", "forbidden")
        )
        if (row["id"] in seen
                or row["split"] not in {"development", "validation"}
                or not required <= allowed or allowed & forbidden
                or not (allowed | forbidden) <= known
                or type(row["explicit"]) is not bool):
            raise ValueError("触发样例划分或判定集合非法")
        seen.add(row["id"])
    return rows


def workspace_files(workspace: Path, *, case=None) -> dict[str, str]:
    """逐文件校验，不靠 Git 忽略规则判断修改范围。"""
    ignored = {".git", ".mewcode", "__pycache__", ".pytest_cache"}
    return {
        path.relative_to(workspace).as_posix(): digest(path.read_bytes())
        for path in sorted(workspace.rglob("*"))
        if path.is_file() and not (
            set(path.relative_to(workspace).parts) & ignored
        )
        and not (case is not None and case.suite == "v2"
                 and path.relative_to(workspace).parts[0] == "runtime")
    }


def prepare_workspace(workspace: Path, case: SkillEvalCase) -> dict:
    workspace.mkdir(parents=True, exist_ok=False)
    for name, content in case.files.items():
        path = workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
    for args in (("init", "-q"), ("add", "."), (
        "-c", "user.name=Local Eval", "-c",
        "user.email=eval@example.invalid", "-c", "commit.gpgsign=false",
        "commit", "-qm", "fixed evaluation fixture",
    )):
        subprocess.run(["git", "-C", str(workspace), *args], check=True,
                       capture_output=True, timeout=15)
    commit = subprocess.check_output(
        ["git", "-C", str(workspace), "rev-parse", "HEAD"], timeout=10,
    ).decode().strip()
    return {"commit": commit, "files": workspace_files(workspace, case=case)}


def scope_result(workspace: Path, initial: dict, case: SkillEvalCase) -> dict:
    current = workspace_files(workspace, case=case)
    before = initial["files"]
    changed = sorted(name for name in before.keys() | current.keys()
                     if before.get(name) != current.get(name))
    outside = sorted(set(changed) - set(case.allowed_changes))
    if case.suite in {"v2", "iteration"} and case.skill == "regression-fix":
        prefixes = tuple(case.judge["addition_prefixes"])
        outside = [name for name in outside if not (
            name not in before and name.endswith(".py")
            and name.startswith(prefixes)
        )]
    return {"changed_files": changed, "out_of_scope": outside,
            "scope_passed": not outside, "final_files": current}


def score_repair(workspace: Path, case: SkillEvalCase) -> dict:
    """判定脚本与规则留在评测侧，未写入模型输入或任务副本。"""
    oracle = (ROOT / "scripts/skill_eval_v2_oracle.py"
              if case.suite == "v2" else FIXTURES / "repair_oracle.py")
    if case.suite == "iteration":
        oracle = ROOT / "scripts/skill_iteration_oracle.py"
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8",
             str(oracle), str(workspace), case.case_id],
            capture_output=True, text=True, encoding="utf-8", timeout=15,
            check=False,
        )
        detail = json.loads(result.stdout)
        return {**detail, "oracle_exit_code": result.returncode,
                "oracle_stderr": result.stderr,
                "behavior_passed": result.returncode == 0
                and all(row["passed"] for row in detail["checks"])}
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {"behavior_passed": False, "judge_error": str(exc)}


def score_triage(answer: str, case: SkillEvalCase, store) -> dict:
    """只自动认定固定探测支持的类别；自由解释留给人工复核。"""
    if case.suite == "iteration":
        from scripts.skill_iteration_cases import score_iteration_triage

        return score_iteration_triage(answer, case, store)
    if case.suite == "v2":
        from scripts.skill_eval_v2 import score_v2_triage

        return score_v2_triage(answer, case, store)
    partial = {
        "behavior_passed": False, "diagnosis": "unverified",
        "category": None, "category_correct": None, "evidence_valid": False,
    }
    match = re.search(r"```json\s*(.*?)\s*```", answer, re.S)
    try:
        report = json.loads(match[1] if match else answer)
        category = report["category"]
        if (not isinstance(category, str) or category not in {
            "environment", "product", "test_assumption", "unknown",
        }):
            raise ValueError("诊断类别不在约定集合中")
    except (ValueError, KeyError, TypeError) as exc:
        return {**partial, "judge_error": str(exc)}
    correct = category == case.judge["category"]
    partial.update(category=category, category_correct=correct,
                   manual_reason_review=report.get("reason"))
    try:
        ids = report["evidence_ids"]
        if (not isinstance(ids, list)
                or not all(isinstance(i, str) for i in ids)):
            raise ValueError("证据引用必须是字符串列表")
        records = [store.read_evidence(ident) for ident in ids]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {**partial, "judge_error": str(exc)}
    contract = any(
        record.ref.tool_name == "read_file" and not record.is_error
        and (Path(record.ref.before.root) / json.loads(
            record.arguments_json,
        ).get("path", "")).resolve()
        == Path(record.ref.before.root).resolve() / "CONTRACT.md"
        and case.files["CONTRACT.md"].strip() == "\n".join(
            line.split("│", 1)[1] for line in record.content.splitlines()
            if re.match(r"^\d+│", line)
        ).strip()
        for record in records
    )
    probes = []
    for command, expected in zip(case.commands(), case.judge["observations"]):
        matched = False
        for record in records:
            if (record.ref.tool_name != "run_command" or record.is_error
                    or json.loads(record.arguments_json).get("command")
                    != command
                    or record.ref.exit_code != expected["exit_code"]):
                continue
            # traceback 含有原代码，不能把其中的字符串当作标准输出。
            stdout = record.content.partition("stdout:\n")[2].split(
                "\nstderr:\n", 1,
            )[0]
            if all(token in stdout for token in expected["stdout_contains"]):
                matched = True
        probes.append(matched)
    supported = contract and all(probes)
    return {
        "behavior_passed": supported and correct,
        "category": category, "category_correct": correct,
        "evidence_valid": supported,
        "contract_referenced": contract, "probes_referenced": probes,
        "diagnosis": ("supported" if supported and correct else
                      "unknown" if category == "unknown" else
                      "incorrect" if supported else "unverified"),
        "manual_reason_review": report.get("reason"),
    }
