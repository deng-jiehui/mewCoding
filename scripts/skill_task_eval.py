"""T4.3 完整任务对照；默认只准备计划，--real 才创建远程 Provider。"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import replace
from datetime import datetime
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
for source in (ROOT, ROOT / "src"):
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))

from mewcode.config import load_config  # noqa: E402
from mewcode.errors import ProviderError  # noqa: E402
from mewcode.providers.base import Done, Provider  # noqa: E402
from mewcode.providers.openai import OpenAIProvider  # noqa: E402
from scripts.eval_skills import run_comparison  # noqa: E402
from scripts.skill_eval_cases import load_cases, write_json  # noqa: E402
from scripts.skill_eval_assessment import (  # noqa: E402
    DIAGNOSTIC_POLICIES, POLICY,
)


class BoundedTaskOpenAI(OpenAIProvider):
    """仅本批评测发送输出上限，生产 Provider 不变。"""

    def _payload(self, messages, system, tools):
        payload = super()._payload(messages, system, tools)
        payload["max_tokens"] = self._cfg.max_tokens
        return payload


class TaskEvaluationProvider(Provider):
    """逐请求独享并关闭连接，异常结束不会被 Agent 当作完成。"""

    def __init__(self, config):
        self.config = config

    async def stream(self, messages, *, system=None, tools=None):
        if self.config.protocol == "openai":
            inner = BoundedTaskOpenAI(self.config)
            valid = {"stop", "tool_calls"}
        else:
            from mewcode.providers.anthropic import AnthropicProvider

            inner = AnthropicProvider(self.config)
            valid = {"end_turn", "tool_use", "stop_sequence"}
        try:
            async for event in inner.stream(
                messages, system=system, tools=tools,
            ):
                yield event
                if isinstance(event, Done) and event.stop_reason not in valid:
                    raise ProviderError(
                        f"评测响应未正常结束：{event.stop_reason}",
                    )
        finally:
            await inner._client.aclose()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real", action="store_true")
    parser.add_argument("--config", type=Path, default=ROOT / "mewcode.yaml")
    parser.add_argument("--model", default="gpt-6-luna")
    parser.add_argument("--suite", choices=["v1", "v2"], default="v2")
    parser.add_argument(
        "--split", choices=["validation", "development", "all"],
        default="validation",
    )
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--max-calls", type=int, default=10)
    parser.add_argument("--max-response-tokens", type=int, default=1536)
    parser.add_argument("--diagnostic-policy", choices=DIAGNOSTIC_POLICIES,
                        default="dimensions",
                        help="新运行默认分项待审；frozen 仅用于复现历史口径")
    parser.add_argument("--supplement", type=Path,
                        help="只从已有结果补充诊断分项，不调用模型")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if args.supplement:
        if args.real:
            parser.error("补充报告不能同时运行真实模型")
        from scripts.skill_task_reporting import write_diagnostic_supplement

        write_diagnostic_supplement(args.supplement)
        print(args.supplement.resolve())
        return 0
    if min(args.repeats, args.max_calls, args.max_response_tokens) < 1:
        parser.error("重复、调用和输出上限必须为正数")
    cases = load_cases(None if args.split == "all" else args.split,
                       suite=args.suite)
    plan = {
        "evaluation": "skill-task", "model": args.model,
        "suite": args.suite,
        "split": args.split, "repeats": args.repeats,
        "tasks": len(cases) * args.repeats * 2,
        "max_calls_per_task": args.max_calls,
        "max_total_requests": len(cases) * args.repeats * 2 * args.max_calls,
        "max_response_tokens": args.max_response_tokens,
        "group_order": "alternate_by_case_and_repeat",
        "cases": [{"id": c.case_id, "sha256": c.sha256,
                   "difficulty": c.difficulty} for c in cases],
        "cost": None, "automatic_rerun": False,
        "diagnostic_policy": args.diagnostic_policy,
        "diagnostic_policy_version": (
            POLICY if args.diagnostic_policy == "dimensions"
            else "frozen-by-suite"
        ),
    }
    output = args.output or ROOT / ".mewcode/evals" / datetime.now().strftime(
        "skill-task-%Y%m%d-%H%M%S-%f",
    )
    if not args.real:
        output.mkdir(parents=True, exist_ok=False)
        write_json(output / "plan.json", plan)
    else:
        loaded = load_config(args.config)
        config = replace(
            loaded, model=args.model, max_iterations=args.max_calls,
            max_tokens=args.max_response_tokens, thinking_budget=0,
        )

        def factory(case, group, repeat):
            print(f"{case.case_id} / {group} / {repeat}", flush=True)
            return TaskEvaluationProvider(config)

        report = asyncio.run(run_comparison(
            output, factory, config=config, cases=cases, repeats=args.repeats,
            max_calls=args.max_calls, stop_on_provider_error=True,
            run_plan=plan,
            diagnostic_policy=args.diagnostic_policy,
        ))
        print(output.resolve())
        return 2 if report["stopped"] else 0
    print(output.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
