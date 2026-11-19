"""T4.4 按所选组别迁移比较；默认本地计划，--real 才发送真实请求。"""

import argparse
import asyncio
from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
import shutil
import sys


ROOT = Path(__file__).resolve().parents[1]
for source in (ROOT, ROOT / "src"):
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))

from mewcode.config import load_config  # noqa: E402
from mewcode.skills.loader import load_body, scan_layers  # noqa: E402
from mewcode.tools import default_registry  # noqa: E402
from scripts.eval_skills import run_one, source_manifest  # noqa: E402
from scripts.skill_eval_cases import (  # noqa: E402
    digest, load_cases, write_json,
)
from scripts.skill_task_eval import TaskEvaluationProvider  # noqa: E402
from scripts.skill_eval_assessment import (  # noqa: E402
    DIAGNOSTIC_POLICIES, POLICY,
)


BASELINE = ROOT / "tests/fixtures/skills/evals/iteration-baseline"
CANDIDATE = ROOT / "tests/fixtures/skills/evals/iteration-candidate"
GROUPS = ("baseline", "old_skill", "candidate")
NAMES = ("regression-fix", "failure-triage")


def versions(root):
    known = {spec.name for spec in default_registry().specs()}
    index, errors = scan_layers([("builtin", root)], known)
    if errors or not set(NAMES) <= index.keys():
        raise ValueError(f"评测 Skill 不完整：{errors}")
    result = {}
    for name in NAMES:
        skill = load_body(index[name])
        result[name] = {
            "content_hash": skill.content_hash,
            "resources": dict(skill.resource_hashes),
            "entry_characters": len((root / name / "SKILL.md").read_text(
                encoding="utf-8",
            )),
        }
    return result


def freeze(output, max_calls, model, groups=GROUPS, *,
           diagnostic_policy="dimensions"):
    if diagnostic_policy not in DIAGNOSTIC_POLICIES:
        raise ValueError("未知诊断评测口径")
    if (not groups or len(set(groups)) != len(groups)
            or not set(groups) <= set(GROUPS)):
        raise ValueError("评测组别非法或重复")
    baseline = json.loads(
        (BASELINE / "baseline.json").read_text(encoding="utf-8"),
    )
    for relative, expected in baseline["files"].items():
        if digest((BASELINE / relative).read_bytes()) != expected:
            raise ValueError("旧版快照变化，停止而非覆盖旧版本")
    output.mkdir(parents=True, exist_ok=False)
    roots = {}
    for group, source in (
        ("old_skill", BASELINE / "baseline-skills"),
        ("candidate", CANDIDATE),
    ):
        if group not in groups:
            continue
        destination = output / "skills" / group
        for name in NAMES:
            shutil.copytree(
                source / name, destination / name,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
        roots[group] = destination.resolve()
    cases = load_cases(suite="iteration")
    plan = {
        "evaluation": "skill-experience-transfer", "model": model,
        "groups": list(groups), "tasks": len(cases) * len(groups),
        "max_calls_per_task": max_calls,
        "max_total_requests": len(cases) * len(groups) * max_calls,
        "max_response_tokens": 3072, "cost": None, "automatic_rerun": False,
        "candidate_adoption": "not_adopted",
        "diagnostic_policy": diagnostic_policy,
        "diagnostic_policy_version": (
            POLICY if diagnostic_policy == "dimensions"
            else "frozen-by-suite"
        ),
        "skill_versions": {
            group: versions(root) for group, root in roots.items()
        },
        "cases": [{"id": c.case_id, "sha256": c.sha256,
                   "difficulty": c.difficulty} for c in cases],
        "source_manifest": source_manifest(),
        "group_order": [list(groups), list(reversed(groups))],
        "manual_review": "根因机制、反例是否误用、引用来源及修复实际验证必须复核",
        "acceptance": "逐题不退化且调用或token下降，或额外成本换来明确验收改善；单次探索不作稳定收益结论",
    }
    write_json(output / "plan.json", plan)
    return cases, roots, plan


async def run(output, config, cases, roots, plan):
    rows = []
    for index, case in enumerate(cases):
        for group in plan["group_order"][index % 2]:
            def factory(case, group, repeat):
                print(f"{case.case_id} / {group}", flush=True)
                return TaskEvaluationProvider(config)

            row = await run_one(
                output / case.case_id / group, case, group, 1, factory,
                config=config, max_calls=plan["max_calls_per_task"],
                rates=None,
                skill_root=roots.get(group),
                diagnostic_policy=plan["diagnostic_policy"],
            )
            rows.append(row)
            write_json(output / "results.json", rows)
            # 任一异常先保留本批，不自动重跑或继续消耗预算。
            if row["error"] or row["warnings"] or row["provider_errors"]:
                return rows, True
    return rows, False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real", action="store_true")
    parser.add_argument("--config", type=Path, default=ROOT / "mewcode.yaml")
    parser.add_argument("--model", default="gpt-6-luna")
    parser.add_argument("--max-calls", type=int, default=15)
    parser.add_argument("--groups", nargs="+", choices=GROUPS,
                        default=list(GROUPS))
    parser.add_argument("--diagnostic-policy", choices=DIAGNOSTIC_POLICIES,
                        default="dimensions")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if args.max_calls < 1:
        parser.error("请求上限须为正数")
    output = args.output or ROOT / ".mewcode/evals" / datetime.now().strftime(
        "phase15-t4-4-%Y%m%d-%H%M%S-%f",
    )
    if len(set(args.groups)) != len(args.groups):
        parser.error("组别不能重复")
    cases, roots, plan = freeze(
        output, args.max_calls, args.model, args.groups,
        diagnostic_policy=args.diagnostic_policy,
    )
    if args.real:
        config = replace(
            load_config(args.config), model=args.model, thinking_budget=0,
            max_tokens=3072, max_iterations=args.max_calls,
        )
        rows, stopped = asyncio.run(run(output, config, cases, roots, plan))
        report = {"stopped": stopped, "tasks_completed": len(rows),
                  "requests": sum(r["usage"]["calls"] for r in rows),
                  "cost": None, "results": rows,
                  "conclusion": "待人工复核，不自动接受或改写 Skill"}
        write_json(output / "report.json", report)
        lines = ["# T4.4 迁移对照结果", "", "费用未知；单次探索，结论待人工复核。", "",
                 "| 题目 | 组别 | 总验收 | 请求 | token |",
                 "| --- | --- | --- | --- | --- |"]
        for row in rows:
            verdict = ("待人工复核" if row["accepted"] is None else
                       "通过" if row["accepted"] else "未通过")
            lines.append(
                f'| {row["case_id"]} | {row["group"]} | {verdict} | '
                f'{row["usage"]["calls"]} | {row["usage"]["total_tokens"]} |',
            )
        (output / "report.md").write_text(
            "\n".join(lines) + "\n", encoding="utf-8",
        )
        print(output.resolve())
        return 2 if stopped else 0
    print(output.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
