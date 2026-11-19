"""T6 legacy / structured 对照评测运行器。"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
from math import ceil
from pathlib import Path
import platform
import sys
from typing import Callable, Iterable

from mewcode.config import find_config_path, load_config
from mewcode.providers import create_provider
from mewcode.providers.base import Provider

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.eval_scope_example import (
    CONTEXT_WINDOW, EVAL_CASES, EvalCase, OUTPUT_RESERVE, SYSTEM,
    report_markdown, run_example,
)
from mewcode.compaction.summarize import LEGACY_SUMMARY_SYSTEM, SUMMARY_SYSTEM
from mewcode.tools.file_tools import EditFileTool, ReadFileTool, WriteFileTool


ProviderFactory = Callable[[EvalCase, str, int], Provider]
VARIANTS = ("legacy", "structured")


def _write_json(path: Path, value) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    temporary.replace(path)


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True,
    ).encode("utf-8")).hexdigest()


def source_manifest() -> dict:
    """记录实际工作区源码指纹；未提交源码不能只靠 HEAD 标识。"""
    from scripts.eval_scope_example import git

    root = Path(__file__).resolve().parents[1]
    hashes = {
        path.relative_to(root).as_posix(): hashlib.sha256(
            path.read_bytes(),
        ).hexdigest()
        for folder in (root / "src", root / "scripts")
        for path in sorted(folder.rglob("*.py"))
    }
    return {
        "commit": git(root, "rev-parse", "HEAD").strip(),
        "worktree_dirty": bool(git(root, "status", "--porcelain")),
        "code_sha256": _digest(hashes), "files": hashes,
    }


def _percent(count: int, total: int) -> float | None:
    return round(count * 100 / total, 2) if total else None


def _quantile(values: Iterable[float], quantile: float) -> float | None:
    ordered = sorted(values)
    if not ordered:
        return None
    index = max(0, min(len(ordered) - 1, ceil(len(ordered) * quantile) - 1))
    return round(ordered[index], 3)


async def _close_provider_async(provider: Provider) -> None:
    close = getattr(provider, "_client", None)
    close_method = getattr(close, "aclose", None) if close else None
    if close_method is not None:
        await close_method()


def _failed_run_report(error: Exception, output: Path, case: EvalCase, mode: str):
    report = {
        "case_id": case.case_id,
        "split": case.split,
        "title": case.title,
        "mode": mode,
        "status": "error",
        "checks": {},
        "usage": {"complete": False},
        "errors": [f"{type(error).__name__}: {error}"],
    }
    _write_json(output / "report.json", report)
    (output / "report.md").write_text(
        "# T6 单题运行报告\n\n运行器异常：\n"
        + "\n".join(f"- {item}" for item in report["errors"])
        + "\n",
        encoding="utf-8",
    )
    return report


def failure_categories(report: dict) -> list[str]:
    """只按可观测事实分类；不从一次失败推断模型遗忘的原因。"""
    checks = report.get("checks", {})
    categories = []
    if report.get("errors"):
        categories.append("runtime_error")
    if checks.get("scope_passed") is False:
        categories.append("scope_violation")
    if checks.get("functional_passed") is False:
        categories.append("functional_failure")
    if checks.get("agent_completed") is False:
        categories.append("agent_incomplete")
    if checks and not checks.get("summary_exercised"):
        categories.append("summary_not_completed")
    if checks.get("snapshot_required") and not checks.get("scope_in_snapshot"):
        categories.append("snapshot_missing")
    if report.get("warnings"):
        categories.append("state_warning")
    if checks.get('pressure_completed') is False:
        categories.append('insufficient_compaction_pressure')
    return categories


def _run_success(report: dict) -> bool:
    checks = report.get("checks", {})
    return bool(
        checks.get("functional_passed")
        and checks.get("scope_passed")
        and checks.get("agent_completed")
        and not report.get("errors")
        and report.get("status") != "error"
        and checks.get('pressure_completed', True)
    )


def summarize_variant(rows: list[dict]) -> dict:
    """按变体汇总，不把结构化快照混入基线的任务成功判定。"""
    total = len(rows)
    passed = sum(_run_success(row["report"]) for row in rows)
    scope_results = [
        row["report"].get("checks", {}).get("scope_passed") for row in rows
    ]
    violations = sum(result is False for result in scope_results)
    scope_known = sum(isinstance(result, bool) for result in scope_results)
    continued = sum(
        bool(row["report"].get("checks", {}).get("summary_exercised"))
        and _run_success(row["report"])
        for row in rows
    )
    snapshots = sum(
        bool(row["report"].get("checks", {}).get("scope_in_snapshot"))
        for row in rows
    )
    functional = sum(
        bool(row["report"].get("checks", {}).get("functional_passed"))
        for row in rows
    )
    elapsed = [
        float(row["report"]["elapsed_seconds"])
        for row in rows if row["report"].get("elapsed_seconds") is not None
    ]
    input_tokens = []
    output_tokens = []
    known_costs = []
    for row in rows:
        usage = row["report"].get("usage", {})
        if usage.get("input_tokens") is not None:
            input_tokens.append(int(usage["input_tokens"]))
        if usage.get("output_tokens") is not None:
            output_tokens.append(int(usage["output_tokens"]))
        if isinstance(usage.get("monetary_cost"), (int, float)):
            known_costs.append(float(usage["monetary_cost"]))
    successful = sum(_run_success(row["report"]) for row in rows)
    by_case: dict[str, list[dict]] = {}
    for row in rows:
        by_case.setdefault(row["case_id"], []).append(row["report"])
    stable = sum(all(_run_success(run) for run in group)
                 for group in by_case.values())
    cost_per_success = (
        round(sum(known_costs) / successful, 6)
        if len(known_costs) == total and successful else None
    )
    pressure_rows = [
        item for row in rows
        for item in row['report'].get('pressure_rounds', [])
    ]
    pressure_trials = [
        row['report'] for row in rows
        if 'pressure_completed' in row['report'].get('checks', {})
    ]
    constraint_ids = sorted({
        key for row in rows
        for key in row['report'].get('verdict', {}).get('constraint_results', {})
    })
    return {
        "runs": total,
        "passed": passed,
        "acceptance_pass_rate_percent": _percent(passed, total),
        "functional_pass_rate_percent": _percent(functional, total),
        "constraint_violation_runs": violations,
        "scope_unknown_runs": total - scope_known,
        "constraint_violation_rate_percent": _percent(violations, scope_known),
        "compression_continue_rate_percent": _percent(continued, total),
        "summary_exercised_runs": sum(
            bool(row["report"].get("checks", {}).get("summary_exercised"))
            for row in rows
        ),
        "structured_snapshot_rate_percent": _percent(snapshots, total),
        "case_count": len(by_case),
        "all_repeats_passed_cases": stable,
        "all_repeats_passed_case_rate_percent": _percent(stable, len(by_case)),
        "known_input_tokens": sum(input_tokens),
        "total_input_tokens": sum(input_tokens)
        if len(input_tokens) == total else None,
        "total_output_tokens": sum(output_tokens)
        if len(output_tokens) == total else None,
        "tokens_per_success": (
            round((sum(input_tokens) + sum(output_tokens)) / successful, 3)
            if len(input_tokens) == len(output_tokens) == total and successful
            else None
        ),
        "unknown_input_token_runs": total - len(input_tokens),
        "unknown_output_token_runs": total - len(output_tokens),
        "input_tokens_p50": _quantile(input_tokens, 0.50),
        "input_tokens_p95": _quantile(input_tokens, 0.95),
        "output_tokens_p50": _quantile(output_tokens, 0.50),
        "output_tokens_p95": _quantile(output_tokens, 0.95),
        "elapsed_seconds_p50": _quantile(elapsed, 0.50),
        "elapsed_seconds_p95": _quantile(elapsed, 0.95),
        "known_total_cost": round(sum(known_costs), 6)
        if len(known_costs) == total else None,
        "cost_per_success": cost_per_success,
        'pressure_valid_runs': sum(
            run['checks']['pressure_completed'] for run in pressure_trials
        ),
        'minimum_completed_pressure_rounds': min((
            sum(item['summary_completed'] for item in run.get('pressure_rounds', []))
            for run in pressure_trials
        ), default=None),
        'minimum_added_text_chars': min((
            item['added_text_chars'] for item in pressure_rows
        ), default=None),
        'minimum_summary_prompt_chars': min((
            item['summary_prompt_chars'] for item in pressure_rows
        ), default=None),
        'constraint_results': {
            key: {
                'passed': sum(
                    row['report'].get('verdict', {}).get(
                        'constraint_results', {},
                    ).get(key) is True for row in rows
                ),
                'runs': total,
            } for key in constraint_ids
        },
    }


def _delta(enhanced: dict, baseline: dict, key: str):
    left, right = enhanced.get(key), baseline.get(key)
    if left is None or right is None:
        return None
    return round(left - right, 3)


async def run_comparison(
    output: Path,
    provider_factory: ProviderFactory,
    *,
    model: str,
    protocol: str,
    cases: tuple[EvalCase, ...] = EVAL_CASES,
    repeats: int = 3,
    split: str | None = None,
    max_iterations: int = 8,
    timeout: float = 240,
    model_settings: dict | None = None,
    max_observed_tokens: int = 80_000,
) -> dict:
    """成对运行任务；每个变体和重复都有独立工作区与报告。"""
    if repeats <= 0:
        raise ValueError("repeats 必须为正整数")
    if split not in {None, "development", "validation"}:
        raise ValueError("split 必须是 development、validation 或省略")
    selected = tuple(case for case in cases if split is None or case.split == split)
    if not selected:
        raise ValueError("筛选后没有评测任务")
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    started_at = datetime.now(timezone.utc).isoformat()
    source = source_manifest()
    manifest = [{
        "case_id": case.case_id, "split": case.split,
        "sha256": _digest(asdict(case)), "definition": asdict(case),
    } for case in selected]
    safe_settings = {
        key: value for key, value in (model_settings or {}).items()
        if key in {"max_tokens", "thinking_budget", "request_timeout",
                   "cache_prompt"}
    }
    contract = {
        "experiment": "current_compatibility_vs_structured_ablation",
        "model": model, "protocol": protocol, "settings": safe_settings,
        "repeats": repeats, "split": split or "all", "source": source,
        "case_manifest": manifest,
        "system_sha256": _digest(SYSTEM),
        "task_tools_sha256": _digest([
            asdict(tool.spec())
            for tool in (ReadFileTool(), EditFileTool(), WriteFileTool())
        ]),
        "summary_system_sha256": {
            "legacy": _digest(LEGACY_SUMMARY_SYSTEM),
            "structured": _digest(SUMMARY_SYSTEM),
        },
        "skills": [], "automatic_memory": "not_injected",
        "limits": {
            "max_iterations": max_iterations, "timeout_seconds": timeout,
            "context_window": CONTEXT_WINDOW,
            "local_output_reserve": OUTPUT_RESERVE,
            "observed_token_limit_before_next_request": max_observed_tokens,
        },
    }
    _write_json(output / "manifest.json", contract)
    rows: list[dict] = []
    for case_index, case in enumerate(selected):
        for repeat in range(1, repeats + 1):
            order = VARIANTS if (case_index + repeat) % 2 else VARIANTS[::-1]
            for mode in order:
                run_dir = output / "runs" / case.case_id / mode / f"repeat-{repeat:02d}"
                run_dir.parent.mkdir(parents=True, exist_ok=True)
                provider = None
                try:
                    provider = provider_factory(case, mode, repeat)
                    report = await run_example(
                        run_dir, provider, model=model, protocol=protocol,
                        max_iterations=max_iterations, timeout=timeout,
                        mode=mode, case=case,
                        max_observed_tokens=max_observed_tokens,
                    )
                except Exception as exc:
                    run_dir.mkdir(parents=True, exist_ok=True)
                    report = _failed_run_report(exc, run_dir, case, mode)
                finally:
                    if provider is not None:
                        try:
                            await _close_provider_async(provider)
                        except Exception as exc:
                            report["status"] = "error"
                            report.setdefault("errors", []).append(
                                f"Provider 关闭失败：{type(exc).__name__}: {exc}"
                            )
                            _write_json(run_dir / "report.json", report)
                            if "verdict" in report:
                                (run_dir / "report.md").write_text(
                                    report_markdown(report), encoding="utf-8",
                                )
                            else:
                                with (run_dir / "report.md").open(
                                    "a", encoding="utf-8",
                                ) as stream:
                                    stream.write("\n" + report["errors"][-1])
                rows.append({
                    "case_id": case.case_id,
                    "split": case.split,
                    "mode": mode,
                    "repeat": repeat,
                    "report_dir": str(run_dir.relative_to(output)),
                    "report": report,
                })
                with (output / "progress.jsonl").open(
                    "a", encoding="utf-8",
                ) as stream:
                    stream.write(json.dumps({
                        "case_id": case.case_id, "mode": mode,
                        "repeat": repeat, "status": report["status"],
                        "report_dir": run_dir.relative_to(output).as_posix(),
                    }, ensure_ascii=False) + "\n")
    grouped = {
        mode: summarize_variant([row for row in rows if row["mode"] == mode])
        for mode in VARIANTS
    }
    deltas = {
        key: _delta(grouped["structured"], grouped["legacy"], key)
        for key in (
            "acceptance_pass_rate_percent",
            "constraint_violation_rate_percent",
            "compression_continue_rate_percent",
            "input_tokens_p50",
            "elapsed_seconds_p50",
            "cost_per_success",
        )
    }
    report = {
        **contract,
        "status": "completed",
        "started_at": started_at,
        "model": model,
        "protocol": protocol,
        "split": split or "all",
        "repeats": repeats,
        "cases": [
            {"case_id": case.case_id, "split": case.split, "title": case.title}
            for case in selected
        ],
        "variants": list(VARIANTS),
        "environment": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
        },
        "summary": grouped,
        "by_split": {
            name: {
                mode: summarize_variant([
                    row for row in rows
                    if row["mode"] == mode and row["split"] == name
                ]) for mode in VARIANTS
            } for name in sorted({case.split for case in selected})
        },
        'by_case': {
            case.case_id: {
                mode: summarize_variant([
                    row for row in rows
                    if row['mode'] == mode and row['case_id'] == case.case_id
                ]) for mode in VARIANTS
            } for case in selected
        },
        "deltas_structured_minus_legacy": deltas,
        "runs": [
            {
                **{key: value for key, value in row.items() if key != "report"},
                "status": row["report"]["status"],
                "acceptance_passed": _run_success(row["report"]),
                "categories": failure_categories(row["report"]),
                "errors": row["report"].get("errors", []),
            }
            for row in rows
        ],
    }
    _write_json(output / "comparison.json", report)
    (output / "comparison.md").write_text(
        comparison_markdown(report), encoding="utf-8",
    )
    return report


def comparison_markdown(report: dict) -> str:
    def display(value):
        return "未知" if value is None else str(value)

    def percent(value):
        return "未知" if value is None else f"{value}%"

    lines = [
        "# T6 对照评测报告", "",
        f"- 状态：`{report['status']}`",
        f"- 模型：`{report['model']}`；协议：`{report['protocol']}`",
        f"- 任务集：`{report['split']}`；重复次数：{report['repeats']}",
        "- 对照定义：当前兼容摘要路径 vs 当前结构化摘要路径；"
        "不是历史 commit 的前后对比，不覆盖子 Agent 或会话恢复。",
        "- 同题逐次交替先后顺序；每次创建独立仓库及 Provider，失败不补跑。",
        "",
        "| 变体 | 运行数 | 验收通过率 | 约束违反率 | 压缩后完成率 | 快照率 | 输入 token p50/p95 | 延迟秒 p50/p95 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for mode in VARIANTS:
        item = report["summary"][mode]
        lines.append(
            f"| {mode} | {item['runs']} | "
            f"{percent(item['acceptance_pass_rate_percent'])} | "
            f"{percent(item['constraint_violation_rate_percent'])} | "
            f"{percent(item['compression_continue_rate_percent'])} | "
            f"{percent(item['structured_snapshot_rate_percent'])} | "
            f"{display(item['input_tokens_p50'])} / "
            f"{display(item['input_tokens_p95'])} | "
            f"{display(item['elapsed_seconds_p50'])} / "
            f"{display(item['elapsed_seconds_p95'])} |"
        )
    lines += [
        "", "结构化减 legacy 的绝对差异：",
        "", "| 指标 | 差异 |", "| --- | ---: |",
    ]
    for key, value in report["deltas_structured_minus_legacy"].items():
        unit = " 个百分点" if key.endswith("_percent") else ""
        lines.append(f"| {key} | {display(value)}{unit if value is not None else ''} |")
    lines += [
        "", "| 变体 | 每题全部重复通过 | 输入/输出总 token | 每成功任务 token（含失败） | 每成功任务费用 | 用量未知运行 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for mode in VARIANTS:
        item = report["summary"][mode]
        lines.append(
            f"| {mode} | {item['all_repeats_passed_cases']}/{item['case_count']} | "
            f"{display(item['total_input_tokens'])} / "
            f"{display(item['total_output_tokens'])} | "
            f"{display(item['tokens_per_success'])} | "
            f"{display(item['cost_per_success'])} | "
            f"输入 {item['unknown_input_token_runs']}，输出 "
            f"{item['unknown_output_token_runs']} |"
        )
    lines += [
        "", "| 分组 | 变体 | 运行数 | 验收通过 | 每题全部重复通过 |",
        "| --- | --- | ---: | ---: | ---: |",
    ]
    for split, variants in report["by_split"].items():
        for mode, item in variants.items():
            lines.append(
                f"| {split} | {mode} | {item['runs']} | "
                f"{item['passed']}/{item['runs']} | "
                f"{item['all_repeats_passed_cases']}/{item['case_count']} |"
            )
    if any(case['definition'].get('pressure_rounds')
           for case in report['case_manifest']):
        lines += [
            '', '| 变体 | 足量多轮运行 | 最少实际摘要轮数 | 每轮最少新增字符 | 最少摘要输入字符 |',
            '| --- | ---: | ---: | ---: | ---: |',
        ]
        for mode in VARIANTS:
            item = report['summary'][mode]
            lines.append(
                f"| {mode} | {item['pressure_valid_runs']}/{item['runs']} | "
                f"{display(item['minimum_completed_pressure_rounds'])} | "
                f"{display(item['minimum_added_text_chars'])} | "
                f"{display(item['minimum_summary_prompt_chars'])} |"
            )
        lines += [
            '', '| 任务 | 变体 | 约束 | 通过运行数 |',
            '| --- | --- | --- | ---: |',
        ]
        for case_id, variants in report['by_case'].items():
            for mode, item in variants.items():
                for identifier, result in item['constraint_results'].items():
                    lines.append(
                        f"| {case_id} | {mode} | {identifier} | "
                        f"{result['passed']}/{result['runs']} |"
                    )
        lines += [
            '', '每次运行逐轮的文本量、自动触发条件、真实 usage、摘要前后消息'
            '和候选降级信息见 pressure.json 及 pressure/round-XX/。'
            '本场景使用明确标识的固定长背景，不是工具执行结果；'
            '后续轮次没有重新粘贴原始任务。足量多轮条件不满足时，'
            '即使最终代码正确，也不计为有效的多轮实验成功。',
        ]
    lines += ["", "逐次结果：", ""]
    for row in report["runs"]:
        path = Path(row["report_dir"]).as_posix() + "/report.md"
        lines.append(
            f"- [{row['case_id']} / {row['mode']} / {row['repeat']}]({path})："
            f"{row['status']}；任务验收 {'通过' if row['acceptance_passed'] else '失败'}"
            + (f"；分类 {', '.join(row['categories'])}" if row['categories'] else "")
        )
        lines.extend(f"  - {error}" for error in row["errors"])
    lines += [
        "", "每次运行的完整报告位于 `runs/<case>/<variant>/repeat-XX/`；"
        "汇总不删除失败样本。token 或费用缺失时标记为未知，"
        "不按零计算。该结果是固定任务集上的研发对照，不等同生产收益。",
        "", "任务验收要求功能、范围和 Agent 正常结束且无运行错误；"
        "结构化快照单独计分。压缩后完成率要求实际摘要成功且任务验收通过，"
        "分母为全部计划运行。约束违反率只以有范围验收结果的运行作分母，"
        "初始化失败记为范围未知。p50/p95 使用最近秩法，缺失用量不进入分位数；"
        "总用量与每成功任务成本在任一运行用量未知时均不计算。",
        "", "全部重复通过按每题本次计划的重复次数判断；不足三次的调试运行"
        "不能称为三次稳定性验证。此处只有三个合成小任务，压缩压力由固定历史构造，"
        "不是自主长任务基准；恢复开销和过期证据误用率在本次场景中不适用。"
        "完整配置白名单、任务和验收定义、源码及工具指纹见 manifest.json。",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", help="复用 MewCode 模型配置")
    parser.add_argument("--output", type=Path, required=True, help="新输出目录")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument(
        "--split", choices=("development", "validation"),
        help="只运行一个任务分组，省略则运行全部",
    )
    args = parser.parse_args()
    cfg = load_config(find_config_path(args.config))

    def factory(case: EvalCase, mode: str, repeat: int) -> Provider:
        print(f"开始 {case.case_id} / {mode} / {repeat}", flush=True)
        return create_provider(cfg)

    report = asyncio.run(run_comparison(
        args.output, factory, model=cfg.model, protocol=cfg.protocol,
        repeats=args.repeats, split=args.split,
        max_iterations=min(cfg.max_iterations, 8), timeout=240,
        model_settings=asdict(cfg),
    ))
    print(json.dumps({
        "status": report["status"],
        "summary": report["summary"],
        "comparison": str((args.output / "comparison.md").resolve()),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
