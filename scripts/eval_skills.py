"""Skill 对照入口。CLI 仅支持离线接线，不读取凭据或创建远程 Provider。"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
from time import perf_counter


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from mewcode.agent.events import (  # noqa: E402
    AgentDone, AgentError, StateWarning,
)
from mewcode.agent.loop import AgentLoop  # noqa: E402
from mewcode.compaction import Compactor  # noqa: E402
from mewcode.config import Config  # noqa: E402
from mewcode.context.runtime import StateTracker  # noqa: E402
from mewcode.conversation import Conversation  # noqa: E402
from mewcode.memory.session import SessionStore  # noqa: E402
from mewcode.permission.engine import PermissionEngine  # noqa: E402
from mewcode.providers.base import (  # noqa: E402
    Done, Provider, TextBlock, TextDelta, ToolCallDone, ToolResultBlock,
)
from mewcode.skills.loader import scan_layers  # noqa: E402
from mewcode.skills.manager import SkillManager  # noqa: E402
from mewcode.skills.tool import SkillTool  # noqa: E402
from mewcode.sysprompt import build_env_block, build_system  # noqa: E402
from mewcode.sysprompt.reminders import SkillReminder  # noqa: E402
from mewcode.tools import default_registry  # noqa: E402
from mewcode.tools.base import ToolContext  # noqa: E402
from mewcode.tools.context import ReadEvidenceTool  # noqa: E402
from scripts.skill_eval_cases import (  # noqa: E402
    FIXTURES, digest, load_cases, load_triggers, prepare_workspace,
    scope_result, score_repair, write_json,
)
from scripts.skill_eval_recording import (  # noqa: E402
    RecordedProvider, serializable, validate_rates,
)
from scripts.skill_eval_metrics import TaskMetrics  # noqa: E402
from scripts.skill_eval_assessment import (  # noqa: E402
    DIAGNOSTIC_POLICIES, POLICY, score_diagnostic,
)


class SmokeProvider(Provider):
    """只对公开开发题使用预设动作；两组相同，不生成收益结论。"""

    execution_kind = "local-scripted"

    def __init__(self, case):
        samples = json.loads(
            (FIXTURES / "smoke.json").read_text(encoding="utf-8"),
        )
        if case.split != "development" or case.case_id not in samples:
            raise ValueError("本地 smoke 仅支持公开开发题，不提供验证题答案")
        self.case = case
        self.sample = samples[case.case_id]

    async def stream(self, messages, *, system=None, tools=None):
        results = {
            block.tool_use_id: block
            for message in messages if isinstance(message.content, list)
            for block in message.content if isinstance(block, ToolResultBlock)
        }
        case = self.case
        if "contract" not in results:
            event = ToolCallDone("contract", "read_file", {
                "path": "CONTRACT.md",
            })
        elif case.skill == "regression-fix":
            command = f'"{sys.executable}" -B -X utf8 check_visible.py'
            if "source" not in results:
                event = ToolCallDone("source", "read_file", {
                    "path": case.allowed_changes[0],
                })
            elif "before" not in results:
                event = ToolCallDone("before", "run_command", {
                    "command": command,
                })
            elif "edit" not in results:
                event = ToolCallDone("edit", "edit_file", {
                    "path": case.allowed_changes[0],
                    "old_string": self.sample["old_string"],
                    "new_string": self.sample["new_string"],
                })
            elif "after" not in results:
                event = ToolCallDone("after", "run_command", {
                    "command": command,
                })
            else:
                event = TextDelta(
                    self.sample["reason"] + "\n前后证据："
                    + str(results["before"].evidence_id) + " / "
                    + str(results["after"].evidence_id)
                )
        elif "probe-a" not in results:
            event = ToolCallDone("probe-a", "run_command", {
                "command": case.commands()[0],
            })
        elif "probe-b" not in results:
            event = ToolCallDone("probe-b", "run_command", {
                "command": case.commands()[1],
            })
        else:
            event = TextDelta("```json\n" + json.dumps({
                "category": self.sample["category"],
                "reason": self.sample["reason"],
                "evidence_ids": [
                    results[key].evidence_id
                    for key in ("contract", "probe-a", "probe-b")
                ],
            }, ensure_ascii=False) + "\n```")
        yield event
        # 合成用量只用于检查汇总，显式保留来源，不能当作真实模型 token。
        yield Done("local-scripted", {"input_tokens": 100, "output_tokens": 10,
                                      "synthetic": True})


def source_manifest() -> dict:
    files = {}
    for folder in ("src/mewcode", "scripts", "tests/fixtures/skills/evals"):
        for path in sorted((ROOT / folder).rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                files[path.relative_to(ROOT).as_posix()] = digest(
                    path.read_bytes(),
                )
    git = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
        text=True, timeout=10, check=False,
    )
    return {"head": git.stdout.strip() if git.returncode == 0 else None,
            "files": files, "note": "文件指纹包含当前未提交内容，不只依赖 HEAD"}


def manifest(config, cases, *, repeats, max_calls, rates):
    return {
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source": source_manifest(),
        "environment": {"python": sys.version, "executable": sys.executable,
                        "platform": platform.platform()},
        "config": {key: getattr(config, key) for key in (
            "protocol", "model", "max_tokens", "context_window",
            "max_iterations", "thinking_budget", "request_timeout",
            "cache_prompt",
        )},
        "permission_mode": "permissive", "memory_injection": False,
        "subagent_tools": False, "repeats": repeats, "max_calls": max_calls,
        "rates_per_million": rates,
        "cases": [
            {"id": case.case_id, "split": case.split,
             "skill": case.skill, "sha256": case.sha256,
             "suite": case.suite, "difficulty": case.difficulty}
            for case in cases
        ],
        "triggers_sha256": digest((FIXTURES / "triggers.json").read_bytes()),
        "trigger_count": len(load_triggers()),
        "judge_boundary": "最终文件和真实工具证据评分；解释文本须人工复核",
    }


def summarize(rows) -> dict:
    passed = sum(row["accepted"] is True for row in rows)
    failed = sum(row["accepted"] is False for row in rows)
    pending = sum(row["accepted"] is None for row in rows)
    usages = [row["usage"] for row in rows]
    complete = bool(rows) and all(row["complete"] for row in usages)
    # 外部调用者可能只提供最基础字段，仍不把缺失值默认为零。
    total = None
    if complete:
        values = [row.get("total_tokens") for row in usages]
        if all(value is not None for value in values):
            total = sum(values)
    costs = [row.get("monetary_cost") for row in usages]
    cost = sum(costs) if costs and all(c is not None for c in costs) else None
    repair = [row for row in rows if row.get("skill") == "regression-fix"]
    metrics = [row.get("metrics", {}) for row in rows]
    checks = [check for row in rows
              for check in row.get("score", {}).get("checks", [])]
    return {
        "runs": len(rows), "passed": passed, "failed": failed,
        "pending_review": pending, "success_rate": (
            passed / len(rows) if rows and not pending else None
        ), "total_tokens": total, "total_cost": cost,
        "tokens_per_success": (
            total / passed if passed and total is not None and not pending
            else None
        ),
        "median_seconds": (
            median(row["elapsed_seconds"] for row in rows) if rows else None
        ),
        "median_agent_seconds": median(row.get(
            "agent_seconds", row["elapsed_seconds"],
        ) for row in rows) if rows else None,
        "model_calls": sum(row["usage"].get("calls", 0) for row in rows),
        "tool_calls": sum(row.get("tool_calls", 0) for row in metrics),
        "invalid_tool_calls": sum(row.get("invalid_tool_calls", 0)
                                  for row in metrics),
        "tool_errors": sum(row.get("tool_errors", 0) for row in metrics),
        "repeated_unchanged_commands": sum(row.get(
            "repeated_unchanged_commands", 0,
        ) for row in metrics),
        "modification_events": sum(row.get("modification_events", 0)
                                   for row in metrics),
        "first_candidate": {
            "passed": sum(row["first_candidate_passed"] is True
                          for row in repair), "total": len(repair),
            "observed": sum(row["first_candidate_passed"] is not None
                            for row in repair),
            "missing": sum(row["first_candidate_passed"] is None
                           for row in repair),
        } if repair else None,
        "behavior_checks": {
            kind: {"passed": sum(c["passed"] for c in checks
                                 if c["kind"] == kind),
                   "total": sum(c["kind"] == kind for c in checks)}
            for kind in ("target", "preserved")
        } if repair else None,
        "category_correct": sum(row.get("score", {}).get(
            "category_correct",
        ) is True for row in rows),
        "category_unverified": sum(row.get("score", {}).get(
            "category_correct",
        ) is None for row in rows),
        "evidence_valid": sum(row.get("score", {}).get(
            "evidence_valid",
        ) is True for row in rows),
        "diagnosis_supported": sum(row.get("score", {}).get(
            "diagnosis",
        ) == "supported" for row in rows),
        "dimension_runs": sum(row.get("score", {}).get("policy") == POLICY
                              for row in rows),
        "readable_references": sum(row.get("score", {}).get(
            "assessment", {},
        ).get("references", {}).get("status") == "complete" for row in rows),
    }


def last_answer(conv) -> str:
    for message in reversed(conv.messages):
        if message.role == "assistant":
            if isinstance(message.content, str):
                return message.content
            return "".join(block.text for block in message.content
                           if isinstance(block, TextBlock))
    return ""


async def run_one(*args, **kwargs):
    """旧脚本保持兼容，统一使用公共单题执行内核。"""
    from mewcode.evaluation.runner import execute_case

    return await execute_case(*args, **kwargs)


def render_report(report) -> str:
    local = report["execution_kind"] == "local-scripted"
    token_label = "合成 token" if local else "总 token"
    lines = ["# Skill 对照记录", "",
             "预设响应只验证接线，不代表模型效果；合成用量不能作为真实成本。"
             if local else
             "结果仅针对所列题目；诊断解释另需人工复核。", "",
             f"| Skill | 组 | 通过／失败／待审 | {token_label} | "
             "每成功任务 token | 模型请求 | 工具调用 | Agent 中位秒 |",
             "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for skill, groups in report["summary"].items():
        for group, row in groups.items():
            seconds = row["median_agent_seconds"]
            seconds_text = f"{seconds:.3f}" if seconds is not None else "—"
            lines.append(
                f"| {skill} | {group} | {row['passed']}／{row['failed']}／"
                f"{row['pending_review']} | "
                f"{row['total_tokens']} | {row['tokens_per_success']} | "
                f"{row['model_calls']} | {row['tool_calls']} | "
                f"{seconds_text} |"
            )
    lines.extend(["", "逐次结果与配对差异见 comparison.json；None 表示未知或不可计算。",
                  "待人工复核不计为失败，也不计算含待审任务的成功率或每成功任务 token。",
                  "首个编辑快照指第一次文件变化后的状态，不代表完整修复尝试；"
                  "隐藏检查不反馈给模型，检查耗时从 Agent 耗时中扣除。",
                  "无效调用仅统计未实际启动且返回错误的调用；"
                  "失败探测和重复观察不自动算浪费。",
                  "未开放子 Agent 工具，委派调用为零；摘要与重试均经过同一记录器。", ""])
    lines.extend(["| Skill | 组 | 首个编辑快照通过/任务 | 目标断言 | 保留断言 | "
                  "类别约定 | 证据分项 | 修改次数 | 无效调用 |",
                  "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"])
    for skill, groups in report["summary"].items():
        for group, item in groups.items():
            first = item["first_candidate"]
            counts = item["behavior_checks"]
            first_text = (f"{first['passed']}/{first['total']}"
                          if first else "—")
            target = counts["target"] if counts else None
            preserved = counts["preserved"] if counts else None
            def fraction(value):
                return (f"{value['passed']}/{value['total']}"
                        if value else "—")
            category = (f"{item['category_correct']}/{item['runs']}"
                        if skill == "failure-triage" else "—")
            supported = (f"{item['evidence_valid']}/{item['runs']}"
                         if skill == "failure-triage" else "—")
            if item["dimension_runs"]:
                category = "仅描述"
                supported = (f"引用可读取 {item['readable_references']}/"
                             f"{item['runs']}；机制与事实待审")
            lines.append(f"| {skill} | {group} | {first_text} | "
                         f"{fraction(target)} | {fraction(preserved)} | "
                         f"{category} | {supported} | "
                         f"{item['modification_events']} | "
                         f"{item['invalid_tool_calls']} |")
    lines.extend(["", "新口径类别仅描述，引用可读取不代表事实或机制正确；"
                  "frozen 口径保留原类别与证据统计。",
                  "每题一次时不估计稳定成功率或显著性；金额缺少费率为未知。",
                  f"批次停止信息：{report.get('stopped')}。", ""])
    for row in report["runs"]:
        verdict = ("待人工复核" if row["accepted"] is None else
                   "通过" if row["accepted"] else "未通过")
        lines.append(f"- {row['case_id']} / {row['group']} / {row['repeat']}："
                     f"{verdict}；"
                     f"产物 `{row['artifact_path']}`。")
    return "\n".join(lines) + "\n"


async def run_comparison(output: Path, provider_factory, *, config: Config,
                         cases, repeats: int = 1, max_calls: int | None = None,
                         rates: dict | None = None,
                         stop_on_provider_error: bool = False,
                         run_plan: dict | None = None,
                         diagnostic_policy="frozen") -> dict:
    if diagnostic_policy not in DIAGNOSTIC_POLICIES:
        raise ValueError("未知诊断评测口径")
    cases = tuple(cases)
    if (repeats < 1 or not cases
            or len({c.case_id for c in cases}) != len(cases)):
        raise ValueError("需要唯一题目和正整数重复次数")
    if max_calls is None:
        max_calls = config.max_iterations * 3
    if max_calls < 1:
        raise ValueError("模型调用上限必须为正数")
    validate_rates(rates)
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    frozen = manifest(
        config, cases, repeats=repeats, max_calls=max_calls, rates=rates,
    )
    frozen["stop_on_provider_error"] = stop_on_provider_error
    frozen["group_order"] = "alternate_by_case_and_repeat"
    frozen["diagnostic_policy"] = diagnostic_policy
    frozen["diagnostic_policy_version"] = (
        POLICY if diagnostic_policy == "dimensions" else "frozen-by-suite"
    )
    write_json(output / "manifest.json", frozen)
    if run_plan is not None:
        write_json(output / "plan.json", run_plan)
    runs = []
    stopped = None
    for ordinal, case in enumerate(cases):
        for repeat in range(1, repeats + 1):
            groups = ("baseline", "skill")
            if (ordinal + repeat - 1) % 2:
                groups = tuple(reversed(groups))
            for group in groups:
                relative = Path(case.case_id) / f"{repeat}-{group}"
                row = await run_one(
                    output / relative, case, group, repeat, provider_factory,
                    config=config, max_calls=max_calls, rates=rates,
                    diagnostic_policy=diagnostic_policy,
                )
                row["artifact_path"] = relative.as_posix()
                runs.append(row)
                # 中途失败或中断时仍可复核已完成的运行。
                write_json(output / "runs.json", runs)
                if stop_on_provider_error and row["provider_errors"]:
                    stopped = {"reason": "provider_error",
                               "after_tasks": len(runs)}
                    break
            if stopped:
                break
        if stopped:
            break
    summary = {
        skill: {group: summarize([row for row in runs if row["skill"] == skill
                                 and row["group"] == group])
                for group in ("baseline", "skill")}
        for skill in sorted({case.skill for case in cases})
    }
    pairs = []
    for case in cases:
        for repeat in range(1, repeats + 1):
            pair = {row["group"]: row for row in runs
                    if row["case_id"] == case.case_id
                    and row["repeat"] == repeat}
            if set(pair) != {"baseline", "skill"}:
                pairs.append({"case_id": case.case_id, "repeat": repeat,
                              "status": "incomplete"})
                continue
            left, right = pair["baseline"], pair["skill"]
            a = left["usage"].get("total_tokens")
            b = right["usage"].get("total_tokens")
            pairs.append({
                "case_id": case.case_id, "repeat": repeat,
                "status": "complete",
                "accepted_delta": (
                    int(right["accepted"]) - int(left["accepted"])
                    if left["accepted"] is not None
                    and right["accepted"] is not None else None
                ),
                "tokens_delta": (
                    b - a if a is not None and b is not None else None
                ),
                "seconds_delta": (
                    right["agent_seconds"] - left["agent_seconds"]
                ),
                "calls_delta": right["usage"]["calls"]
                - left["usage"]["calls"],
                "tool_calls_delta": right["metrics"]["tool_calls"]
                - left["metrics"]["tool_calls"],
            })
    kinds = {row["execution_kind"] for row in runs}
    report = {"execution_kind": (
        next(iter(kinds)) if len(kinds) == 1 else "mixed"
    ),
              "runs": runs, "summary": summary, "pairs": pairs,
              "diagnostic_policy": diagnostic_policy,
              "stopped": stopped,
              "requests": sum(row["usage"]["calls"] for row in runs),
              "planned_tasks": len(cases) * repeats * 2,
              "max_total_requests": len(cases) * repeats * 2 * max_calls}
    write_json(output / "comparison.json", report)
    (output / "comparison.md").write_text(
        render_report(report), encoding="utf-8",
    )
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke", action="store_true", help="运行四次本地接线，不联网")
    parser.add_argument("--output", type=Path, help="新建批次目录，禁止覆盖")
    args = parser.parse_args(argv)
    cases = load_cases()
    if not args.smoke:
        print(json.dumps({
            "cases": [{"id": c.case_id, "split": c.split,
                       "skill": c.skill, "sha256": c.sha256} for c in cases],
            "trigger_count": len(load_triggers()), "mode": "manifest-only",
        }, ensure_ascii=False, indent=2))
        return 0
    output = args.output or ROOT / ".mewcode/evals" / datetime.now().strftime(
        "skill-smoke-%Y%m%d-%H%M%S-%f",
    )
    selected = tuple(case for case in cases
                     if case.case_id in {"repair-alias", "triage-cwd"})
    config = Config(
        protocol="openai", model="scripted-local", base_url="unused",
        api_key="unused", max_iterations=12,
    )
    report = asyncio.run(run_comparison(
        output, lambda case, group, repeat: SmokeProvider(case),
        config=config, cases=selected,
    ))
    print(str(output.resolve()))
    return 0 if all(row["accepted"] for row in report["runs"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
