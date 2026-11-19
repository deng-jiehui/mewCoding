"""批次执行进程：串行使用冻结版本，所有实际请求共享批次额度。"""

from __future__ import annotations

import argparse
import asyncio
import traceback
from pathlib import Path

from .importer import register_artifacts
from .model import Assessment, utc_now
from .store import EvaluationStore


async def run_batch(root: Path, batch_id: str):
    store = EvaluationStore(root)
    batch = store.batch(batch_id)
    if batch["status"] == "planned":
        batch["status"] = "running"
        store.update_batch(batch)
    if batch["status"] != "running":
        return
    from mewcode.config import Config, load_config
    from mewcode.evaluation.runner import execute_case
    from scripts.eval_skills import SmokeProvider
    from scripts.skill_eval_cases import SkillEvalCase

    draft = batch["draft"]
    cfg = Config(
        **batch["config"],
        api_key=(
            load_config(Path(draft["config_path"])).api_key
            if draft["mode"] == "real"
            else "unused-local"
        ),
    )
    cases = {
        r["case_id"]: SkillEvalCase(
            **{
                **r,
                "allowed_changes": tuple(r["allowed_changes"]),
            }
        )
        for r in batch["cases"]
    }

    def factory(case, group, repeat):
        if draft["mode"] == "scripted":
            return SmokeProvider(case)
        from scripts.skill_task_eval import TaskEvaluationProvider

        return TaskEvaluationProvider(cfg)

    try:
        for row in store.runs(batch_id):
            if row["status"] != "queued":
                continue
            if store.batch(batch_id)["status"] != "running":
                break
            if store.calls(batch_id) >= draft["max_total_calls"]:
                batch["status"] = "interrupted"
                batch["stop_reason"] = "budget_exhausted"
                store.update_batch(batch)
                break
            row["status"] = "running"
            row["started_at"] = utc_now()
            store.update_run(row)
            case = cases[row["case_id"]]
            result = await execute_case(
                Path(row["directory"]),
                case,
                row["group"],
                row["repeat"],
                factory,
                config=cfg,
                max_calls=draft["max_calls_per_run"],
                rates=None,
                skill_root=Path(row["skill_root"])
                if row.get("skill_root")
                else None,
                diagnostic_policy=draft["diagnostic_policy"],
                before_request=lambda call, rid=row["run_id"]: (
                    store.acquire_request(rid, call)
                ),
                grading_path=(Path(batch["snapshot"]["root"]).parent
                              / "grading" / (case.case_id + ".json"))
                if case.suite == "swebench-lite" else None,
            )
            row["raw"] = result
            row["ended_at"] = utc_now()
            row["status"] = (
                "completed" if result["completed"] else "interrupted"
            )
            store.update_run(row)
            unavailable = bool(
                result.get("error") or result.get("provider_errors")
            )
            unavailable = unavailable or bool(
                result["score"].get("judge_error")
                and case.skill == "regression-fix"
            )
            if case.suite == "swebench-lite":
                # 官方已完成判题时，保留解决结果；执行中断由运行状态单独描述。
                unavailable = bool(result["score"].get("judge_error"))
            accepted = result["accepted"]
            store.assess(
                row["run_id"],
                Assessment(
                    status="unavailable"
                    if unavailable
                    else (
                        "passed"
                        if accepted is True
                        else "failed"
                        if accepted is False
                        else "pending_review"
                    ),
                    solved=None if unavailable else accepted,
                    raw_accepted=accepted,
                    source="runner",
                    scorer_version=batch["scorer_version"],
                    reason=(result["score"].get("judge_error")
                            or result["acceptance_status"])
                    if case.suite == "swebench-lite"
                    else result.get("error") or result["acceptance_status"],
                ).model_dump(),
            )
            register_artifacts(store, row["run_id"], Path(row["directory"]))
        batch = store.batch(batch_id)
        if batch["status"] == "running":
            batch["status"] = (
                "completed"
                if all(
                    r["status"] == "completed" for r in store.runs(batch_id)
                )
                else "interrupted"
            )
            if batch["status"] == "interrupted":
                batch["stop_reason"] = (
                    "budget_exhausted"
                    if store.calls(batch_id) >= draft["max_total_calls"]
                    else "agent_incomplete"
                )
        batch["ended_at"] = utc_now()
        store.update_batch(batch)
        from .service import EvaluationService

        service = EvaluationService(root)
        if batch["status"] != "completed":
            service._interrupt_runs(
                batch_id, batch.get("stop_reason", "worker_exited")
            )
        output = Path(batch["snapshot"]["root"]).parent
        for suffix in ("json", "md"):
            (
                output / ("results.json" if suffix == "json" else "report.md")
            ).write_text(
                service.export(batch_id, suffix),
                encoding="utf-8",
            )
    except BaseException as exc:
        batch = store.batch(batch_id)
        batch.update(
            status="error",
            error=f"{type(exc).__name__}: {exc}",
            traceback=traceback.format_exc(),
            ended_at=utc_now(),
        )
        store.update_batch(batch)
        for run in store.runs(batch_id):
            if run["status"] not in {"running", "scoring"}:
                continue
            run.update(
                status="error", ended_at=utc_now(), error=batch["error"]
            )
            store.update_run(run)
            store.assess(
                run["run_id"],
                Assessment(
                    status="unavailable",
                    source="runner",
                    reason=batch["error"],
                    scorer_version=batch["scorer_version"],
                ).model_dump(),
            )
            register_artifacts(store, run["run_id"], Path(run["directory"]))
        raise
    finally:
        from .service import EvaluationService

        EvaluationService(root).learning.sync_batch(batch_id)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--batch-id", required=True)
    args = parser.parse_args()
    asyncio.run(run_batch(args.root, args.batch_id))


if __name__ == "__main__":
    main()
