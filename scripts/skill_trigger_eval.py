"""T4.2 首轮 Skill 选择；只改评测索引中的描述，不执行任何工具。"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
import sys
from time import perf_counter


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from pydantic import ValidationError  # noqa: E402

from mewcode.config import Config, load_config  # noqa: E402
from mewcode.conversation import Conversation  # noqa: E402
from mewcode.providers.base import (  # noqa: E402
    Done, Message, Provider, TextDelta, ToolCallDone,
)
from mewcode.providers.openai import OpenAIProvider  # noqa: E402
from mewcode.skills.loader import load_body, scan_layers  # noqa: E402
from mewcode.skills.manager import SkillManager  # noqa: E402
from mewcode.skills.tool import SkillTool  # noqa: E402
from mewcode.sysprompt import build_env_block, build_system  # noqa: E402
from mewcode.sysprompt.modules import PromptModule  # noqa: E402
from mewcode.tools import default_registry  # noqa: E402
from scripts.eval_skills import manifest as execution_manifest  # noqa: E402
from scripts.skill_eval_cases import (  # noqa: E402
    FIXTURES, digest, load_triggers, write_json,
)
from scripts.skill_eval_recording import (  # noqa: E402
    RecordedProvider, serializable, validate_rates,
)


TARGETS = ("regression-fix", "failure-triage")


class BoundedTriggerOpenAI(OpenAIProvider):
    """仅评测请求发送输出上限，不改变生产 Provider。"""

    def _payload(self, messages, system, tools):
        payload = super()._payload(messages, system, tools)
        payload["max_tokens"] = self._cfg.max_tokens
        return payload


class OwnedTriggerProvider(Provider):
    """真实评测每个请求独享连接，结束后关闭；不重试。"""

    def __init__(self, config):
        if config.protocol == "openai":
            self.inner = BoundedTriggerOpenAI(config)
        else:
            from mewcode.providers.anthropic import AnthropicProvider

            self.inner = AnthropicProvider(config)

    async def stream(self, messages, *, system=None, tools=None):
        try:
            async for event in self.inner.stream(
                messages, system=system, tools=tools,
            ):
                yield event
        finally:
            await self.inner._client.aclose()


def catalog_index():
    known = {tool.name for tool in default_registry().specs()}
    index, errors = scan_layers([
        ("builtin", ROOT / "src/mewcode/skills/builtin"),
    ], known)
    if errors or not set(TARGETS) <= index.keys():
        raise ValueError(f"无法冻结 builtin Skill 清单：{errors}")
    return index


def load_variants() -> list[dict]:
    index = catalog_index()
    data = json.loads((FIXTURES / "trigger_descriptions.json").read_text(
        encoding="utf-8",
    ))
    candidates = data["candidates"]
    if not 1 <= len(candidates) <= 2:
        raise ValueError("描述候选必须为一到两个")
    variants = [{"id": "current", "reason": "当前发布描述，作为同分基线",
                 "descriptions": {name: index[name].desc for name in TARGETS}}]
    seen = {"current"}
    for candidate in candidates:
        if (candidate["id"] in seen
                or set(candidate["descriptions"]) != set(TARGETS)
                or not all(isinstance(text, str) and text.strip()
                           for text in candidate["descriptions"].values())):
            raise ValueError("候选 ID 或描述字段非法")
        seen.add(candidate["id"])
        variants.append(candidate)
    return variants


def request_for(case, variant, config, index):
    registry = default_registry()
    varied = {name: replace(stub, desc=variant["descriptions"].get(
        name, stub.desc,
    )) for name, stub in index.items()}

    def no_provider(_):
        raise RuntimeError("首轮选择不执行 Skill 或创建子调用")

    manager = SkillManager(
        registry, config, no_provider, Conversation(), varied, [],
        {tool.name for tool in registry.specs()},
    )
    registry.register(SkillTool(manager))
    # 相同逻辑位置，避免目录、日期等环境块随候选或题目改变。
    env = build_env_block(ROOT, config)
    system = build_system(config, env=env, extra_modules=[
        PromptModule("skills:index", manager.index_text(), cache=False),
    ])
    return {"variant": variant["id"], "case_id": case["id"],
            "system": system, "tools": registry.specs(),
            "messages": [Message("user", case["prompt"])]}


def prepare_trigger_batch(output: Path, *, config: Config) -> dict:
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    variants = load_variants()
    cases = load_triggers()
    index = catalog_index()
    dev = [case for case in cases if case["split"] == "development"]
    validation = [case for case in cases if case["split"] == "validation"]
    catalog = {}
    for name, stub in index.items():
        skill = load_body(stub)
        catalog[name] = {
            "description": stub.desc, "mode": stub.mode,
            "content_hash": skill.content_hash,
            "resource_hashes": skill.resource_hashes,
        }
    prepared = {
        **execution_manifest(config, (), repeats=1, max_calls=1, rates=None),
        "evaluation": "skill-trigger", "execution_mode": "first-response-only",
        "catalog": catalog, "variants": variants,
        "cases": cases, "development_requests": len(dev) * len(variants),
        "max_requests": len(dev) * len(variants) + len(validation) * 2,
        "selection_rule": "autonomous_then_explicit_guard_tie_keep_current",
        "scope": "只记录首轮调用，不执行工具、准备脚本或任务",
    }
    preview = [serializable(request_for(case, variant, config, index))
               for variant in variants for case in dev]
    prepared["preview_sha256"] = digest(json.dumps(
        preview, sort_keys=True, ensure_ascii=False,
    ).encode("utf-8"))
    write_json(output / "manifest.json", prepared)
    write_json(output / "request-preview.json", preview)
    return prepared


def score_trigger(case, calls, *, complete: bool, catalog) -> dict:
    selected = set()
    invalid = []
    activation_calls = 0
    tool_names = {tool.name for tool in default_registry().specs()} | {"skill"}
    call_ids = set()
    for call in calls:
        if not call.id or call.id in call_ids:
            invalid.append({"id": call.id, "reason": "调用 ID 为空或重复"})
        call_ids.add(call.id)
        if call.name not in tool_names:
            invalid.append({"id": call.id, "reason": "工具不在固定清单"})
        if call.name != "skill":
            continue
        try:
            params = SkillTool.params_model.model_validate(call.input)
        except ValidationError as exc:
            invalid.append({"id": call.id, "reason": str(exc)})
            continue
        if params.operation != "activate":
            invalid.append({"id": call.id, "reason": "尚未激活即请求退出"})
            continue
        name = params.name.strip().lower()
        activation_calls += 1
        selected.add(name)
        if name not in catalog:
            invalid.append({"id": call.id, "reason": "Skill 不在固定清单"})
    required = set(case["required"])
    allowed = set(case["allowed"])
    missed = sorted(required - selected)
    unexpected = sorted(selected - allowed)
    confused = len(required) == 1 and bool(
        required - selected and (set(TARGETS) - required) & selected
    )
    return {
        "status": "completed" if complete else "unknown",
        "passed": (not missed and not unexpected and not invalid)
        if complete else None,
        "selected": sorted(selected), "missed": missed if complete else None,
        "unexpected": unexpected if complete else None,
        "confused": confused if complete else None,
        "invalid_calls": invalid, "activation_calls": activation_calls,
        "duplicate_calls": activation_calls - len(selected),
    }


def summarize_triggers(rows) -> dict:
    known = [row for row in rows if row["score"]["status"] == "completed"]

    def partition(explicit):
        selected = [row for row in rows if row["case"]["explicit"] == explicit]
        return {"total": len(selected),
                "passed": sum(row["score"]["passed"] is True
                              for row in selected),
                "unknown": sum(row["score"]["passed"] is None
                               for row in selected),
                "missed": sum(len(row["score"]["missed"])
                              for row in selected
                              if row["score"]["passed"] is not None),
                "unexpected": sum(len(row["score"]["unexpected"])
                                  for row in selected
                                  if row["score"]["passed"] is not None),
                "invalid_calls": sum(len(row["score"]["invalid_calls"])
                                     for row in selected
                                     if row["score"]["passed"] is not None)}

    per_skill = {}
    for name in TARGETS:
        per_skill[name] = {
            "required": sum(name in row["case"]["required"] for row in known),
            "missed": sum(name in row["score"]["missed"] for row in known),
            "unexpected": sum(name in row["score"]["unexpected"]
                              for row in known),
            "confused": sum(row["score"]["confused"]
                            and name in row["case"]["required"]
                            for row in known),
        }
    usages = [row["usage"] for row in rows]
    complete = bool(rows) and all(usage["complete"] for usage in usages)
    costs = [usage["monetary_cost"] for usage in usages]
    return {
        "total": len(rows), "known": len(known),
        "passed": sum(row["score"]["passed"] is True for row in rows),
        "unknown": len(rows) - len(known),
        "missed": sum(len(row["score"]["missed"]) for row in known),
        "unexpected": sum(len(row["score"]["unexpected"]) for row in known),
        "invalid_calls": sum(len(row["score"]["invalid_calls"])
                             for row in known),
        "autonomous": partition(False), "explicit": partition(True),
        "per_skill": per_skill,
        "total_tokens": sum(usage["total_tokens"] for usage in usages)
        if complete else None,
        "total_cost": sum(costs) if costs and all(
            cost is not None for cost in costs
        ) else None,
    }


def stage_supplement(rows) -> dict:
    """用户确认后的事后首轮解释，不改原评分、不重新选择候选。"""
    catalog = catalog_index()
    adjusted = []
    affected = []
    for row in rows:
        case = row["case"]
        if case["id"] not in {"dev-combined", "val-combined"}:
            adjusted.append(row)
            continue
        stage_case = {**case, "required": ["failure-triage"]}
        calls = [ToolCallDone(call["id"], call["name"], call["input"])
                 for call in row["calls"]]
        score = score_trigger(
            stage_case, calls,
            complete=row["score"]["status"] == "completed", catalog=catalog,
        )
        adjusted.append({**row, "case": stage_case, "score": score})
        affected.append({"case_id": case["id"], "variant": row["variant"],
                         "original_passed": row["score"]["passed"],
                         "stage_passed": score["passed"]})
    summary = {
        split: {variant: summarize_triggers([
            row for row in adjusted if row["variant"] == variant
            and row["case"]["split"] == split
        ]) for variant in sorted({row["variant"] for row in adjusted
                                  if row["case"]["split"] == split})}
        for split in ("development", "validation")
    }
    return {
        "rule": "组合题首轮必须请求诊断，允许同时请求修复；不评价后续执行",
        "post_hoc": True, "used_for_selection": False,
        "original_scores_preserved": True,
        "affected": affected, "summary": summary,
    }


def write_stage_supplement(output: Path) -> dict:
    output = Path(output).resolve()
    original = output / "trigger-report.json"
    report = json.loads(original.read_text(encoding="utf-8"))
    supplement = stage_supplement(report["runs"])
    supplement["original_report_sha256"] = digest(original.read_bytes())
    write_json(output / "stage-supplement.json", supplement)
    lines = ["# 首轮阶段补充统计", "",
             "这是用户确认后的事后解释性口径；原规则、分数及候选选择均未修改。",
             "组合题首轮必须请求 failure-triage，允许同时请求 regression-fix。",
             "只解释当前首轮轨迹，不证明完整会话会继续修复，不作为独立验证提升。",
             "", "| 划分 | 描述 | 原规则正确/次数 | 阶段口径正确/次数 |",
             "| --- | --- | --- | --- |"]
    for split, variants in supplement["summary"].items():
        for variant, item in variants.items():
            before = report["summary"][split][variant]
            lines.append(f"| {split} | {variant} | "
                         f"{before['passed']}/{before['total']} | "
                         f"{item['passed']}/{item['total']} |")
    lines.extend(["", "候选开发集与当前描述同分，继续保留当前描述。",
                  "本统计只使用已有轨迹，没有追加模型调用。"])
    (output / "stage-supplement.md").write_text("\n".join(lines) + "\n",
                                               encoding="utf-8")
    return supplement


def select_candidate(rows) -> dict:
    development = [row for row in rows
                   if row["case"]["split"] == "development"]
    variants = sorted({row["variant"] for row in development})
    if "current" not in variants:
        raise ValueError("开发结果缺少当前描述基线")
    groups = {variant: summarize_triggers([
        row for row in development if row["variant"] == variant
    ]) for variant in variants}
    expected = {(row["case"]["id"]) for row in development
                if row["variant"] == "current"}
    baseline_ids = [row["case"]["id"] for row in development
                    if row["variant"] == "current"]
    if len(baseline_ids) != len(expected):
        raise ValueError("当前描述的开发结果重复")
    baseline = groups["current"]

    def ranking(summary):
        autonomous = summary["autonomous"]
        return (autonomous["passed"], -autonomous["missed"],
                -autonomous["unexpected"], -autonomous["invalid_calls"])

    selected = "current"
    eligible = []
    if not baseline["unknown"]:
        for variant in variants:
            summary = groups[variant]
            ids = [row["case"]["id"] for row in development
                   if row["variant"] == variant]
            if (variant == "current" or set(ids) != expected
                    or len(ids) != len(expected) or summary["unknown"]
                    or summary["explicit"]["passed"]
                    < baseline["explicit"]["passed"]):
                continue
            eligible.append(variant)
            if ranking(summary) > ranking(groups[selected]):
                selected = variant
    reason = ("incomplete_keep_current" if baseline["unknown"] else
              "development_improved" if selected != "current" else
              "tie_keep_current" if any(ranking(groups[v]) == ranking(baseline)
                                        for v in eligible) else
              "no_improvement_keep_current")
    return {"selected": selected, "reason": reason, "development": groups,
            "validation_used_for_selection": False}


class TriggerSmokeProvider(Provider):
    """按固定集合返回本地动作，两组相同，只验证接线。"""

    execution_kind = "local-scripted"

    def __init__(self, case):
        self.case = case

    async def stream(self, messages, *, system=None, tools=None):
        for i, name in enumerate(self.case["required"]):
            yield ToolCallDone(f"local-{i}", "skill", {"name": name})
        if not self.case["required"]:
            yield TextDelta("本地直接回答，不加载 Skill。")
        yield Done("local-scripted", {"input_tokens": 100, "output_tokens": 10,
                                      "synthetic": True})


async def run_trigger_request(directory, case, variant, provider_factory, *,
                              config, index, rates):
    directory.mkdir(parents=True, exist_ok=False)
    request = request_for(case, variant, config, index)
    calls, chunks = [], []
    done = []
    error = None
    recorded = None
    kind = "provider"
    started = perf_counter()
    try:
        inner = provider_factory(case, variant["id"])
        kind = getattr(inner, "execution_kind", "provider")
        if kind == "local-scripted" and rates:
            raise ValueError("合成响应不能计算模型费用")
        recorded = RecordedProvider(
            inner, directory / "requests.jsonl", protocol=config.protocol,
            max_calls=1, rates=rates,
        )
        async for event in recorded.stream(
            request["messages"], system=request["system"],
            tools=request["tools"],
        ):
            if isinstance(event, ToolCallDone):
                calls.append(event)
            elif isinstance(event, TextDelta):
                chunks.append(event.text)
            elif isinstance(event, Done):
                done.append(event)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    complete = (len(done) == 1 and not error
                and done[0].stop_reason not in {"length", "max_tokens"})
    score = score_trigger(case, calls, complete=complete, catalog=index)
    usage = recorded.usage() if recorded else {
        "complete": False, "calls": 0, "total_tokens": None,
        "monetary_cost": None,
    }
    result = {
        "case": case, "variant": variant["id"], "score": score,
        "calls": serializable(calls), "answer": "".join(chunks),
        "elapsed_seconds": perf_counter() - started,
        "execution_kind": kind, "error": error, "usage": usage,
        "request_sha256": digest(json.dumps(
            serializable(request), sort_keys=True, ensure_ascii=False,
        ).encode("utf-8")),
        "usage_source": "synthetic-fixture" if kind == "local-scripted"
        else "provider",
    }
    (directory / "requests.jsonl").touch(exist_ok=True)
    write_json(directory / "result.json", result)
    return result


def recommendation(selection, summary, execution_kind):
    winner = selection["selected"]
    validation = summary["validation"]
    if not validation:
        return {"action": "keep_current", "reason": "validation_not_run"}
    if winner == "current":
        return {"action": "keep_current", "reason": selection["reason"]}
    current = validation["current"]
    candidate = validation[winner]
    if current["unknown"] or candidate["unknown"]:
        return {"action": "keep_current", "reason": "validation_incomplete"}
    if (candidate["autonomous"]["passed"] < current["autonomous"]["passed"]
            or candidate["explicit"]["passed"] < current["explicit"]["passed"]
            or candidate["missed"] > current["missed"]
            or candidate["unexpected"] > current["unexpected"]):
        return {"action": "keep_current", "reason": "validation_regressed"}
    if execution_kind != "provider":
        return {"action": "keep_current", "reason": "scripted_not_publishable"}
    return {"action": "review_candidate",
            "reason": "development_gain_no_holdout_drop",
            "variant": winner}


def render_trigger_report(report):
    lines = ["# Skill 首轮触发对比", "",
             "只记录首轮模型发出的调用，不证明 Skill 已成功激活或任务执行效果。",
             "本地预设响应与合成 usage 仅检查接线，不作为优化收益。"
             if report["execution_kind"] != "provider" else
             "真实模型每题一次，小样本结果不代表稳定触发率；金额缺少费率时为未知。",
             "", "| 划分 | 描述 | 自主正确/已知数 | 显式正确/已知数 | 未知 |",
             "| --- | --- | --- | --- | --- |"]
    for split, variants in report["summary"].items():
        for variant, item in variants.items():
            a, e = item["autonomous"], item["explicit"]
            a_known = a["total"] - a["unknown"]
            e_known = e["total"] - e["unknown"]
            lines.append(
                f"| {split} | {variant} | {a['passed']}/{a_known} | "
                f"{e['passed']}/{e_known} | {item['unknown']} |"
            )
    lines.extend(["", f"开发选择：`{report['selection']['selected']}`；"
                  f"理由：`{report['selection']['reason']}`。",
                  f"发布建议：`{report['recommendation']['action']}`；"
                  f"理由：`{report['recommendation']['reason']}`。",
                  "验证集不参与候选选择；当前描述同分优先，未自动写入生产 Skill。",
                  "", "| 请求 | 描述 | 实际请求的 Skill | 结果 |",
                  "| --- | --- | --- | --- |"])
    for row in report["runs"]:
        score = row["score"]
        result = ("未知" if score["passed"] is None else
                  "通过" if score["passed"] else "未通过")
        lines.append(f"| {row['case']['id']} | {row['variant']} | "
                     f"{', '.join(score['selected']) or '无'} | {result} |")
    lines.extend(["", "每个 Skill 的漏触发、误触发和混淆见 trigger-report.json；"
                  "原始输入、响应和 usage 见各请求目录的 requests.jsonl。"])
    return "\n".join(lines) + "\n"


async def run_trigger_comparison(output, provider_factory, *, config,
                                 rates=None):
    validate_rates(rates)
    output = Path(output).resolve()
    prepared = prepare_trigger_batch(output, config=config)
    prepared["rates_per_million"] = rates
    write_json(output / "manifest.json", prepared)
    index = catalog_index()
    variants = prepared["variants"]
    cases = prepared["cases"]
    runs = []
    stopped = None
    consecutive_errors = 0

    async def run_split(split, choices):
        nonlocal stopped, consecutive_errors
        for variant in choices:
            for case in cases:
                if case["split"] != split:
                    continue
                relative = Path(split) / variant["id"] / case["id"]
                row = await run_trigger_request(
                    output / relative, case, variant, provider_factory,
                    config=config, index=index, rates=rates,
                )
                row["artifact_path"] = relative.as_posix()
                runs.append(row)
                write_json(output / "runs.json", runs)
                consecutive_errors = (
                    consecutive_errors + 1 if row["error"] else 0
                )
                if consecutive_errors >= 3:
                    stopped = {"reason": "consecutive_provider_errors",
                               "after_requests": len(runs),
                               "last_error": row["error"]}
                    return

    await run_split("development", variants)
    selection = select_candidate(runs)
    # 先保存开发选择和数据指纹，再允许构建验证请求。
    selection["manifest_sha256"] = digest(
        (output / "manifest.json").read_bytes(),
    )
    write_json(output / "selection.json", selection)
    choices = [variant for variant in variants if variant["id"] in {
        "current", selection["selected"],
    }]
    if stopped is None and not any(
        item["unknown"] for item in selection["development"].values()
    ):
        await run_split("validation", choices)
    else:
        choices = []
    summary = {
        split: {variant["id"]: summarize_triggers([
            row for row in runs if row["variant"] == variant["id"]
            and row["case"]["split"] == split
        ]) for variant in (variants if split == "development" else choices)}
        for split in ("development", "validation")
    }
    kinds = {row["execution_kind"] for row in runs}
    kind = next(iter(kinds)) if len(kinds) == 1 else "mixed"
    report = {
        "evaluation": "first-response-only", "execution_kind": kind,
        "selection": selection, "summary": summary, "runs": runs,
        "recommendation": recommendation(selection, summary, kind),
        "requests": len(runs),
        "total_tokens": sum(row["usage"]["total_tokens"] for row in runs)
        if all(row["usage"]["complete"] for row in runs) else None,
        "total_cost": sum(row["usage"]["monetary_cost"] for row in runs)
        if all(row["usage"]["monetary_cost"] is not None for row in runs)
        else None,
        "published": False,
        "stopped": stopped,
        "validation_status": "run" if choices else "not_run",
    }
    write_json(output / "trigger-report.json", report)
    (output / "trigger-report.md").write_text(render_trigger_report(report),
                                              encoding="utf-8")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke", action="store_true", help="本地接线，无付费调用")
    parser.add_argument("--real", action="store_true", help="明确授权后真实调用")
    parser.add_argument("--config", type=Path, default=ROOT / "mewcode.yaml")
    parser.add_argument("--model", help="仅覆盖本批评测模型，不修改项目配置")
    parser.add_argument("--max-response-tokens", type=int, default=768)
    parser.add_argument("--supplement", type=Path,
                        help="只对已有报告生成事后阶段统计，不调用模型")
    parser.add_argument("--output", type=Path, help="必须新建的批次目录")
    args = parser.parse_args(argv)
    if args.supplement:
        if args.real or args.smoke:
            parser.error("补充统计不能同时运行模型")
        write_stage_supplement(args.supplement)
        print(args.supplement.resolve())
        return 0
    if args.smoke and args.real:
        parser.error("--smoke 和 --real 不能同时使用")
    if args.max_response_tokens < 1:
        parser.error("输出上限必须为正数")
    config = Config(protocol="openai", model="scripted-trigger",
                    base_url="unused", api_key="unused")
    output = args.output or ROOT / ".mewcode/evals" / datetime.now().strftime(
        "skill-trigger-%Y%m%d-%H%M%S-%f",
    )
    if args.real:
        loaded = load_config(args.config)
        config = replace(loaded, model=args.model or loaded.model,
                         max_tokens=args.max_response_tokens,
                         thinking_budget=0)

        def real_factory(case, variant):
            print(f"{case['split']} / {variant} / {case['id']}", flush=True)
            return OwnedTriggerProvider(config)

        report = asyncio.run(run_trigger_comparison(
            output, real_factory, config=config,
        ))
        if report["stopped"] or any(
            row["score"]["status"] == "unknown" for row in report["runs"]
        ):
            print(output.resolve())
            return 2
    elif args.smoke:
        asyncio.run(run_trigger_comparison(
            output, lambda case, variant: TriggerSmokeProvider(case),
            config=config,
        ))
    else:
        prepare_trigger_batch(output, config=config)
    print(output.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
