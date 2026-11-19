"""问题优先的诊断迁移检查；复用现有运行器，两组共用引用助手。"""

import argparse
import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from mewcode.config import load_config  # noqa: E402
from scripts.eval_skills import run_one, source_manifest  # noqa: E402
from scripts.skill_eval_assessment import (  # noqa: E402
    OBSERVATION_PARSER, POLICY,
)
from scripts.skill_eval_cases import (  # noqa: E402
    SkillEvalCase, digest, prepare_workspace, write_json,
)
from scripts.skill_iteration_eval import versions  # noqa: E402
from scripts.skill_task_eval import TaskEvaluationProvider  # noqa: E402


FIXTURE = ROOT / "tests/fixtures/skills/evals/transfer-20261109"
CANDIDATE = ROOT / "tests/fixtures/skills/evals/problem-first-candidate"


def load_case():
    metadata = json.loads((FIXTURE / "case.json").read_text(encoding="utf-8"))
    files = {p.relative_to(FIXTURE / "project").as_posix(): p.read_text(
        encoding="utf-8",
    ) for p in sorted((FIXTURE / "project").rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts}
    sha = digest(json.dumps([metadata, files], ensure_ascii=False,
                            sort_keys=True).encode("utf-8"))
    return SkillEvalCase(
        case_id=metadata["case_id"], skill="failure-triage", split="validation",
        prompt=metadata["prompt"], files=files, allowed_changes=(),
        judge={"category": "product"}, sha256=sha,
        suite="iteration", difficulty=metadata["difficulty"],
    ), metadata


def probe(workspace, module, path, *arguments):
    result = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "-m", module, path, *arguments],
        cwd=workspace, capture_output=True, text=True, encoding="utf-8",
        timeout=10, check=True,
    )
    return json.loads(result.stdout)


def preflight(workspace):
    """先验证题目现象；这些预设探测不计入模型效果。"""
    case, _ = load_case()
    prepare_workspace(workspace, case)
    ascii_cli = probe(workspace, "streamlog.cli", "data/ascii.jsonl")
    ascii_worker = probe(workspace, "streamlog.worker", "data/ascii.jsonl")
    cli = probe(workspace, "streamlog.cli", "data/multilingual.jsonl")
    small = probe(workspace, "streamlog.worker", "data/multilingual.jsonl")
    large = probe(workspace, "streamlog.worker", "data/multilingual.jsonl",
                  "--chunk-bytes", "4096")
    assert ascii_cli == ascii_worker
    assert cli == large and cli != small
    assert cli["count"] == small["count"] == 2
    assert "\ufffd" not in json.dumps(cli, ensure_ascii=False)
    assert "\ufffd" in json.dumps(small, ensure_ascii=False)
    return {"case_sha256": case.sha256, "ascii_agrees": True,
            "unicode_small_chunks_differ": True,
            "large_chunks_agree": True, "same_count": True,
            "model_calls_added": 0}


def prepare(output):
    output.mkdir(parents=True, exist_ok=False)
    case, metadata = load_case()
    checks = preflight(output / "local-fixture")
    write_json(output / "preflight.json", checks)
    skill_root = output / "skills/candidate"
    shutil.copytree(CANDIDATE, skill_root,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    plan = {
        "status": "prepared", "candidate": "problem-first-v6",
        "authorization": "用户要求用工具辅助引用并调整优化思路后再做评估",
        "model": "gpt-6-luna", "groups": ["baseline", "candidate"],
        "max_calls_per_task": 15, "max_total_requests": 30,
        "max_response_tokens": 3072, "cost": None,
        "automatic_rerun": False, "real_requests_issued": 0,
        "diagnostic_policy": "dimensions", "policy_version": POLICY,
        "parser_version": OBSERVATION_PARSER,
        "case_id": case.case_id, "case_sha256": case.sha256,
        "rubric": metadata,
        "candidate_versions": versions(skill_root),
        "common_tools": "两组都使用扩展后的 read_evidence；不把工具收益归因于 Skill",
        "comparison": "新题各运行一次；不按固定对照数验收，不在结果出来后调词重跑",
        "adoption": "not_adopted",
    }
    write_json(output / "plan.json", plan)
    write_json(output / "source-manifest.json", source_manifest())
    return plan


async def run(output, plan):
    assert plan["status"] == "prepared", "已启动批次不得重跑"
    case, _ = load_case()
    assert case.sha256 == plan["case_sha256"]
    skill_root = output / "skills/candidate"
    assert versions(skill_root) == plan["candidate_versions"]
    config = replace(load_config(ROOT / "mewcode.yaml"), model=plan["model"],
                     max_iterations=15, max_tokens=3072, thinking_budget=0)
    plan.update(status="running",
                started_at=datetime.now(timezone.utc).isoformat())
    write_json(output / "plan.json", plan)
    results = []
    for group in plan["groups"]:
        print(f"开始 {case.case_id} / {group}", flush=True)
        row = await run_one(
            output / case.case_id / group, case, group, 1,
            lambda *_: TaskEvaluationProvider(config), config=config,
            max_calls=15, rates=None,
            skill_root=skill_root if group == "candidate" else None,
            diagnostic_policy="dimensions",
        )
        results.append(row)
        write_json(output / "results.json", results)
        plan["real_requests_issued"] = sum(r["usage"]["calls"] for r in results)
        assert plan["real_requests_issued"] <= plan["max_total_requests"]
        print(json.dumps({"group": group, "accepted": row["accepted"],
                          "usage": row["usage"], "error": row["error"],
                          "warnings": row["warnings"]}, ensure_ascii=False),
              flush=True)
        if row["error"] or row["warnings"] or row["provider_errors"]:
            plan["status"] = "stopped"
            write_json(output / "plan.json", plan)
            return 2
        write_json(output / "plan.json", plan)
    plan.update(status="finished",
                finished_at=datetime.now(timezone.utc).isoformat())
    write_json(output / "plan.json", plan)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    path = args.output / "plan.json"
    plan = json.loads(path.read_text(encoding="utf-8")) if path.exists() else (
        prepare(args.output)
    )
    if args.real:
        return asyncio.run(run(args.output, plan))
    print(args.output.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
