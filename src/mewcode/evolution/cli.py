"""准备学习材料，或显式授权后对指定队列项执行一次模型分析。"""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import replace
from pathlib import Path

from mewcode.evaluation.service import EvaluationService

from .analysis import prepare_input
from .reflection import analyze_job


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=Path(".mewcode/evaluation"),
    )
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--real", action="store_true")
    parser.add_argument("--max-calls", type=int, default=0, choices=[0, 1])
    parser.add_argument("--config", type=Path, default=Path("mewcode.yaml"))
    parser.add_argument("--model")
    parser.add_argument("--max-tokens", type=int, default=3072)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if not 128 <= args.max_tokens <= 8192:
        parser.error("输出上限需在 128～8192 之间")
    service = EvaluationService(args.root)
    if not args.real:
        result = prepare_input(service.learning, args.job_id)
    else:
        if args.max_calls != 1:
            parser.error("真实提炼需显式指定 --max-calls 1")
        from mewcode.config import load_config
        from scripts.skill_task_eval import TaskEvaluationProvider

        original = load_config(args.config)
        config = replace(
            original, model=args.model or original.model,
            max_tokens=args.max_tokens, thinking_budget=0,
        )
        result = asyncio.run(analyze_job(
            service.learning, args.job_id, TaskEvaluationProvider(config),
            max_calls=1, model=config.model,
        ))
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text)
    return 1 if result.get("status") == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
