"""同一运行时的单智能体对照。沿用自动组的工具、学习、验收与预算，仅停用委派。"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from mewcode.errors import ConfigError

from .freeze import evaluator_digest, runtime_digest
from .gateway import option, validate_model
from .report import read_batch
from .runner import POLICY, Limits, configuration, save, trial
from .scoring import InfrastructureError, resolve_image
from .suite import select


async def run(
    reference: Path,
    config: Path,
    out: Path,
    max_calls: int,
    *,
    allow_remote: bool = False,
) -> int:
    # 只继承经过校验的实验条件。两组没有共享模型会话、源码、参考答案或个人档案。
    batch = read_batch(reference)
    meta = batch.manifest
    projects = select(meta["split"], list(meta["cases"]))
    if (
        meta["group"] != "auto"
        or meta["endpoint_type"]
        not in ({"local", "remote"} if allow_remote else {"local"})
        or meta["policy_version"] != POLICY
        or meta["runtime_sha256"] != runtime_digest()
        or meta["evaluator_sha256"] != evaluator_digest()
        or meta["temperature"] != 0
        or meta["connect_retries"] not in range(3)
        or meta["max_calls"] != max_calls
        or max_calls < 3 * len(projects) * meta["stage_calls"]
        or any(row["accepted"] is None for row in batch.rows.values())
    ):
        raise ValueError("需要同版本、同预算、端点授权一致且可判分的自动组")
    options = argparse.Namespace(
        config=config,
        allow_remote=allow_remote,
        max_calls=max_calls,
        stage_calls=meta["stage_calls"],
        max_tokens=meta["max_tokens"],
        timeout=meta["timeout"],
        worker_rounds=meta["worker_rounds"],
    )
    cfg = configuration(options, "auto")
    if validate_model(cfg, allow_remote=allow_remote) != meta["endpoint_type"]:
        raise ValueError("模型端点类型与自动组不符")
    if cfg.model != meta["model"] or resolve_image(meta["image"]) != meta["image"]:
        raise ValueError("模型名或本地镜像与自动组不符")
    cfg.collaboration = cfg.collaboration.model_copy(update={"mode": "lead"})
    limits = Limits(max_calls, meta["stage_calls"])
    out.mkdir(parents=True, exist_ok=False)
    save(out / "manifest.json", {**meta, "group": "lead"})
    rows = []
    for project in projects:
        row = await trial(
            project,
            "lead",
            cfg,
            limits,
            out,
            meta["image"],
            meta["timeout"],
            meta["connect_retries"],
        )
        rows.append(row)
        save(out / "results.json", rows)
        if row["accepted"] is None:
            return 2
    read_batch(out)
    return 0 if all(row["accepted"] for row in rows) else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    option(parser)
    parser.add_argument("reference", type=Path, help="同一运行时的自动组归档")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--max-calls", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        return asyncio.run(
            run(
                args.reference,
                args.config,
                args.output,
                args.max_calls,
                allow_remote=args.allow_remote,
            )
        )
    except (
        ConfigError,
        OSError,
        KeyError,
        TypeError,
        ValueError,
        InfrastructureError,
    ) as exc:
        print("单智能体对照启动或复核失败", type(exc).__name__)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
