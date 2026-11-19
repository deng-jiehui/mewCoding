"""前端、脚本与后续进化器共用的评测入口。"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
from dataclasses import asdict
from io import StringIO
from pathlib import Path
from uuid import uuid4

from .importer import ident, import_batch
from .model import Assessment, BatchDraft, LearningFeedback, utc_now
from .store import EvaluationStore


class EvaluationService:
    def __init__(self, root: Path):
        from mewcode.evolution.collector import LearningCollector
        from mewcode.evolution.store import EvolutionStore

        self.store = EvaluationStore(root)
        self.processes = {}
        self.learning = LearningCollector(self, EvolutionStore(root))

    def import_batch(self, source: Path) -> dict:
        batch = import_batch(self.store, Path(source))
        self.learning.sync_batch(batch["batch_id"])
        return batch

    def batches(self) -> list[dict]:
        return self.store.batches()

    def batch(self, batch_id: str) -> dict:
        batch = self.store.batch(batch_id)
        batch["runs"] = [
            self.result(r["run_id"], full=False)
            for r in self.store.runs(batch_id)
        ]
        batch["calls"] = (
            self.store.calls(batch_id)
            if batch["origin"] != "imported"
            else sum(
                (r.get("raw", {}).get("usage") or {}).get("calls", 0)
                for r in batch["runs"]
            )
        )
        return batch

    def result(self, run_id: str, *, full=True) -> dict:
        run = self.store.run(run_id)
        assessments = self.store.assessments(run_id)
        run["assessments"] = assessments
        run["assessment"] = assessments[-1] if assessments else None
        if full:
            if run["status"] in {"running", "interrupted", "error"}:
                from .importer import register_artifacts

                register_artifacts(self.store, run_id, Path(run["directory"]))
            run["artifacts"] = self.store.artifacts(run_id)
            batch = self.store.batch(run["batch_id"])
            task = next(
                (
                    c
                    for c in batch.get("cases", [])
                    if c["case_id"] == run["case_id"]
                ),
                None,
            )
            if task:
                run["task"] = {
                    key: task[key]
                    for key in (
                        "case_id",
                        "prompt",
                        "difficulty",
                        "suite",
                        "split",
                        "allowed_changes",
                        "sha256",
                    )
                }
            else:
                from .artifacts import records

                first = next(
                    (
                        r
                        for r in records(
                            Path(run["directory"]) / "requests.jsonl"
                        )
                        if r.get("event") == "request"
                    ),
                    {},
                )
                prompts = [
                    m["content"]
                    for m in first.get("messages", [])
                    if m.get("role") == "user"
                    and isinstance(m.get("content"), str)
                ]
                run["task"] = {
                    "prompt": prompts[-1] if prompts else None,
                    "source": "recorded_first_request"
                    if prompts
                    else "unrecorded",
                }
        return run

    def assess(
        self, run_id: str, *, solved: bool | None, reviewer: str, reason: str
    ) -> dict:
        run = self.result(run_id)
        if not reviewer.strip() or not reason.strip():
            raise ValueError("复核需要填写复核人和依据")
        assessment = self.store.assess(
            run_id,
            Assessment(
                status="passed"
                if solved is True
                else "failed"
                if solved is False
                else "pending_review",
                solved=solved,
                raw_accepted=run["raw"].get("accepted"),
                source="human",
                reviewer=reviewer,
                reason=reason,
                scorer_version=run["assessment"]["scorer_version"],
            ).model_dump(),
        )
        self.learning.sync_batch(run["batch_id"])
        return assessment

    def artifact(self, artifact_id: str, *, offset=0, limit=65536) -> dict:
        artifact = self.store.artifact(artifact_id)
        path = Path(artifact["path"])
        if offset < 0 or not 1 <= limit <= 1048576:
            raise ValueError("产物分页参数非法")
        with path.open("rb") as stream:
            stream.seek(offset)
            data = stream.read(limit)
            # 分页游标使用字节；遇到中文等多字节字符时读完当前字符。
            for _ in range(3):
                try:
                    data.decode("utf-8")
                    break
                except UnicodeDecodeError as exc:
                    if exc.reason != "unexpected end of data":
                        break
                    extra = stream.read(1)
                    if not extra:
                        break
                    data += extra
        size = path.stat().st_size
        return {
            **artifact,
            "content": data.decode("utf-8", errors="replace"),
            "offset": offset,
            "next_offset": offset + len(data),
            "truncated": offset + len(data) < size,
            "size": size,
        }

    def plan(self, draft: BatchDraft | dict) -> dict:
        from mewcode.config import Config, load_config

        from .cases import case_data, freeze_sources, load_cases

        draft = BatchDraft.model_validate(draft)
        selected = {c.case_id: c for c in load_cases(
            draft.suite, dataset_root=self.store.root / "datasets",
        )}
        if set(draft.case_ids) - selected.keys():
            raise ValueError("题目 ID 不属于所选题库")
        cases = [selected[key] for key in draft.case_ids]
        if draft.suite == "swebench-lite":
            verification_path = (
                self.store.root / "datasets/swebench-lite/verification.json"
            )
            verification = json.loads(verification_path.read_text(encoding="utf-8")) \
                if verification_path.is_file() else {}
            verified = verification.get("cases", {})
            if any(verified.get(c.case_id, {}).get("case_sha256") != c.sha256
                   or verified.get(c.case_id, {}).get("status") != "passed"
                   for c in cases):
                raise ValueError("所选题目的官方评分校验尚未通过，请先完成本地校验")
        if draft.mode == "scripted":
            from scripts.eval_skills import SmokeProvider

            for case in cases:
                SmokeProvider(case)
            cfg = Config(
                protocol="openai",
                model="scripted-local",
                base_url="unused",
                api_key="unused",
            )
        else:
            draft = draft.model_copy(
                update={
                    "config_path": str(Path(draft.config_path).resolve()),
                }
            )
            cfg = load_config(Path(draft.config_path))
        cfg.max_tokens = draft.max_tokens
        cfg.max_iterations = draft.max_calls_per_run
        if draft.model:
            cfg.model = draft.model
        config = asdict(cfg)
        config.pop("api_key")
        batch_id = "batch-" + uuid4().hex[:16]
        directory = self.store.root / "batches" / batch_id
        directory.mkdir(parents=True)
        snapshot = freeze_sources(directory / "snapshot")
        if draft.suite == "swebench-lite":
            from .swebench import freeze_grading

            freeze_grading(self.store.root / "datasets", directory / "grading", cases)
        variants = [v.model_dump() for v in draft.variants]
        for variant in variants:
            if variant["skill_root"]:
                source = Path(variant["skill_root"]).resolve()
                if not source.is_dir():
                    raise ValueError("Skill 版本目录不存在")
                destination = directory / "variants" / variant["name"]
                shutil.copytree(source, destination)
                variant["skill_root"] = str(destination)
                variant["resource_hashes"] = {
                    p.relative_to(destination).as_posix(): hashlib.sha256(
                        p.read_bytes()
                    ).hexdigest()
                    for p in destination.rglob("*")
                    if p.is_file()
                }
        scorer_version = f"{draft.diagnostic_policy}:" + ident(
            json.dumps(
                {
                    k: v
                    for k, v in snapshot["files"].items()
                    if "oracle" in k or "assessment" in k or "cases" in k
                },
                sort_keys=True,
            )
        )
        if draft.suite == "swebench-lite":
            from .swebench import HARNESS

            scorer_version = "swebench:" + HARNESS + ":" + ident(json.dumps(
                [c.judge for c in cases], sort_keys=True,
            ))
        batch = {
            "batch_id": batch_id,
            "name": draft.name,
            "status": "planned",
            "origin": draft.mode,
            "created_at": utc_now(),
            "draft": draft.model_dump(),
            "config": config,
            "cases": [case_data(c) for c in cases],
            "snapshot": snapshot,
            "scorer_version": scorer_version,
            "learning_role": draft.learning_role,
            "environment": {
                "python": sys.version,
                "executable": sys.executable,
                "platform": platform.platform(),
            },
            "variants": variants,
            "sync": {},
        }
        manifest = directory / "manifest.json"
        manifest.write_text(
            json.dumps(batch, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        self.store.put_batch(batch)
        ordinal = 0
        for case in cases:
            for repeat in range(1, draft.repeats + 1):
                order = (
                    variants if ordinal % 2 == 0 else list(reversed(variants))
                )
                for variant in order:
                    run_id = "run-" + uuid4().hex[:20]
                    self.store.put_run(
                        {
                            "run_id": run_id,
                            "batch_id": batch_id,
                            "case_id": case.case_id,
                            "variant": variant["name"],
                            "group": variant["group"],
                            "repeat": repeat,
                            "status": "queued",
                            "raw": {},
                            "review": {},
                            "case_sha256": case.sha256,
                            "source_family": case.judge.get("source_family", case.case_id),
                            "learning_role": draft.learning_role,
                            "skill_root": variant["skill_root"],
                            "created_at": utc_now(),
                            "directory": str(directory / "runs" / run_id),
                        },
                        ordinal,
                    )
                    ordinal += 1
        return batch

    def set_learning_role(self, batch_id: str, role: str):
        if role not in {"development", "held_out", "regression", "unassigned"}:
            raise ValueError("未知数据用途")
        batch = self.store.batch(batch_id)
        history = batch.setdefault("learning_role_history", [])
        history.append(
            {"before": batch["learning_role"], "after": role, "at": utc_now()}
        )
        batch["learning_role"] = role
        self.store.update_batch(batch)
        self.learning.sync_batch(batch_id)

    def learning_feedback(
        self, run_id: str, *, assessment_revision: int | None = None,
    ) -> dict:
        run = self.result(run_id)
        batch = self.store.batch(run["batch_id"])
        assessment = run["assessment"]
        if assessment_revision is not None:
            assessment = next(
                (
                    a for a in run["assessments"]
                    if a["revision"] == assessment_revision
                ),
                None,
            )
            if assessment is None:
                raise KeyError(f"{run_id}:r{assessment_revision}")
        role = batch.get("learning_role", "unassigned")
        if role in {"unassigned", "held_out"}:
            return LearningFeedback(
                run_id=run_id,
                assessment_revision=assessment["revision"]
                if assessment
                else 0,
                availability="withheld",
                reason="当前数据未开放给学习器",
            ).model_dump()
        checks = run["raw"].get("score", {}).get("checks", [])
        return LearningFeedback(
            run_id=run_id,
            assessment_revision=assessment["revision"] if assessment else 0,
            availability="available" if assessment else "unavailable",
            assessment=assessment or {},
            task={
                "case_id": run["case_id"],
                "prompt": run.get("task", {}).get("prompt"),
                "case_sha256": run["raw"].get("case_sha256"),
                "source_family": (
                    run.get("source_family")
                    or run["raw"].get("source_family") or run["case_id"]
                ),
                "learning_role": role,
                "split": run["raw"].get("split"),
            },
            execution={
                "status": run["status"],
                "delivery_completed": run["raw"].get("completed"),
                "stop_reason": run["raw"].get("stop_reason")
                or run.get("stop_reason"),
                "error": run["raw"].get("error"),
                "warnings": run["raw"].get("warnings", []),
            },
            usage=run["raw"].get("usage") or {},
            opik=run.get("opik", {}),
            failed_checks=[c for c in checks if c.get("passed") is False],
            passed_checks=[c for c in checks if c.get("passed") is True],
            source_refs=[
                {
                    "artifact_id": a["artifact_id"],
                    "name": a["name"],
                    **(
                        {"evidence": a["evidence"]}
                        if a.get("evidence")
                        else {}
                    ),
                }
                for a in run["artifacts"]
                if not a["name"].startswith("workspace/")
                or a["name"].startswith("workspace/.mewcode/context/")
            ],
        ).model_dump()

    def call(self, run_id: str, call_id: int) -> dict:
        from .artifacts import call_detail, tool_records

        run = self.result(run_id)
        directory = Path(run["directory"])
        call = call_detail(directory, call_id)
        ids = {
            r["value"]["id"]
            for r in call["responses"]
            if r.get("value", {}).get("type") == "ToolCallDone"
        }
        call["tools"] = [
            r for r in tool_records(directory) if r.get("call_id") in ids
        ]
        call["evidence_refs"] = [
            a
            for a in run["artifacts"]
            if a.get("evidence", {}).get("call_id") in ids
        ]
        return call

    def timeline(self, run_id: str, **kwargs) -> dict:
        from .artifacts import timeline

        return timeline(Path(self.store.run(run_id)["directory"]), **kwargs)

    def diff(self, run_id: str) -> list[dict]:
        from .artifacts import file_diff

        return file_diff(self.store.run(run_id))

    def start(self, batch_id: str) -> dict:
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            batch = self.store.batch(batch_id)
            if batch["origin"] == "imported":
                raise ValueError("历史导入不能重新启动，请创建新的计划")
            if batch["status"] != "planned":
                raise ValueError("只可启动尚未执行的计划")
            if any(b["status"] == "running" for b in self.store.batches()):
                raise ValueError("当前已有运行中的批次")
            batch["status"] = (
                "running"
                if batch["draft"]["max_total_calls"]
                else "interrupted"
            )
            if batch["status"] == "interrupted":
                batch["stop_reason"] = "budget_exhausted"
            db.execute(
                "UPDATE batches SET data=? WHERE id=?",
                (
                    json.dumps(batch, ensure_ascii=False),
                    batch_id,
                ),
            )
        if batch["status"] != "running":
            self._interrupt_runs(batch_id, "budget_exhausted")
            self.learning.sync_batch(batch_id)
            return batch
        snapshot = Path(batch["snapshot"]["root"])
        env = {
            **os.environ,
            "PYTHONPATH": os.pathsep.join(
                [
                    str(snapshot / "src"),
                    str(snapshot),
                ]
            ),
            "PYTHONIOENCODING": "utf-8",
        }
        log_path = snapshot.parent / "worker.log"
        try:
            with log_path.open("a", encoding="utf-8") as log:
                process = subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "mewcode.evaluation.worker",
                        "--root",
                        str(self.store.root),
                        "--batch-id",
                        batch_id,
                    ],
                    cwd=snapshot,
                    env=env,
                    stdout=log,
                    stderr=log,
                )
            self.processes[batch_id] = process
        except BaseException as exc:
            batch.update(status="error", error=str(exc))
            self.store.update_batch(batch)
            self._interrupt_runs(batch_id, "worker_start_failed")
            raise

        def monitor():
            code = process.wait()
            current = self.store.batch(batch_id)
            if current["status"] == "running":
                current.update(
                    status="error" if code else "interrupted",
                    stop_reason="worker_exited",
                    exit_code=code,
                )
                self.store.update_batch(current)
            if current["status"] != "completed":
                self._interrupt_runs(batch_id, "worker_exited")
            # 服务侧接线兼容未携带学习模块的旧冻结执行器。
            self.learning.sync_batch(batch_id)

        threading.Thread(target=monitor, daemon=True).start()
        return batch

    def stop(self, batch_id: str) -> dict:
        batch = self.store.batch(batch_id)
        if batch["status"] != "running":
            return batch
        batch.update(
            status="interrupted",
            stop_reason="user_stopped",
            ended_at=utc_now(),
        )
        self.store.update_batch(batch)
        process = self.processes.get(batch_id)
        if process and process.poll() is None:
            if sys.platform == "win32":
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    capture_output=True,
                    check=False,
                    timeout=10,
                )
            else:
                process.terminate()
        self._interrupt_runs(batch_id, "user_stopped")
        self.learning.sync_batch(batch_id)
        return batch

    def _interrupt_runs(self, batch_id: str, reason: str):
        from .importer import register_artifacts

        for run in self.store.runs(batch_id):
            if run["status"] in {"queued", "running", "scoring"}:
                run.update(
                    status="interrupted",
                    stop_reason=reason,
                    ended_at=utc_now(),
                )
                self.store.update_run(run)
                register_artifacts(
                    self.store, run["run_id"], Path(run["directory"])
                )

    def recover(self):
        batch_ids = {j["batch_id"] for j in self.learning.store.jobs()}
        for batch in self.store.batches():
            if batch["status"] == "running":
                batch.update(
                    status="interrupted", stop_reason="service_restarted"
                )
                self.store.update_batch(batch)
                self._interrupt_runs(batch["batch_id"], "service_restarted")
                batch_ids.add(batch["batch_id"])
            if (
                batch["origin"] != "imported"
                and batch["status"] in {"completed", "interrupted", "error"}
            ):
                batch_ids.add(batch["batch_id"])
        # 即使成绩提交后尚未写入任何队列项，也能补齐本地批次。
        for batch_id in batch_ids:
            self.learning.sync_batch(batch_id)

    def compare(self, baseline_run: str, candidate_run: str) -> dict:
        left, right = self.result(baseline_run), self.result(candidate_run)
        reasons = []
        for field in ("case_id", "repeat"):
            if left.get(field) != right.get(field):
                reasons.append(field)
        lraw, rraw = left["raw"], right["raw"]
        lhash = lraw.get("case_sha256", left.get("case_sha256"))
        rhash = rraw.get("case_sha256", right.get("case_sha256"))
        if not lhash or lhash != rhash:
            reasons.append("case_revision")
        if not left["assessment"] or not right["assessment"]:
            reasons.append("assessment_missing")
        elif (
            left["assessment"]["scorer_version"]
            != right["assessment"]["scorer_version"]
            or left["assessment"]["scorer_version"] == "unknown"
        ):
            reasons.append("scorer_version")
        if left["batch_id"] != right["batch_id"]:
            # 第一版不自动把缺少完整条件的历史跨批结果当作公平对照。
            reasons.append("different_batch")
        if self.store.batch(left["batch_id"])["origin"] == "imported":
            reasons.append("historical_conditions_unfrozen")
        if left["run_id"] == right["run_id"]:
            reasons.append("same_run")
        if left["assessment"] and right["assessment"]:
            for field in ("source", "revision"):
                if left["assessment"].get(field) != right["assessment"].get(
                    field
                ):
                    reasons.append("assessment_" + field)
        states = [
            r["assessment"]["status"] if r["assessment"] else None
            for r in (left, right)
        ]
        outcome = (
            "incomparable"
            if reasons
            else (
                "pending"
                if any(s not in {"passed", "failed"} for s in states)
                else {
                    ("failed", "passed"): "candidate_win",
                    ("passed", "failed"): "regression",
                    ("passed", "passed"): "both_passed",
                    ("failed", "failed"): "both_failed",
                }[tuple(states)]
            )
        )
        return {
            "baseline": left,
            "candidate": right,
            "comparable": not reasons,
            "reasons": reasons,
            "outcome": outcome,
        }

    def compare_batch(
        self, batch_id: str, baseline: str, candidate: str
    ) -> dict:
        runs = self.store.runs(batch_id)
        left = {
            (r["case_id"], r["repeat"]): r
            for r in runs
            if r["variant"] == baseline
        }
        right = {
            (r["case_id"], r["repeat"]): r
            for r in runs
            if r["variant"] == candidate
        }
        pairs = [
            self.compare(left[k]["run_id"], right[k]["run_id"])
            for k in sorted(left.keys() & right.keys())
        ]
        summary = {}
        for pair in pairs:
            summary[pair["outcome"]] = summary.get(pair["outcome"], 0) + 1
        return {
            "pairs": pairs,
            "summary": summary,
            "paired": len(pairs),
            "unpaired": len(left.keys() ^ right.keys()),
        }

    def export(self, batch_id: str, format: str = "json") -> str:
        batch = self.batch(batch_id)
        if format == "json":
            return json.dumps(batch, ensure_ascii=False, indent=2)
        rows = [
            {
                "case_id": r["case_id"],
                "variant": r["variant"],
                "repeat": r["repeat"],
                "run_id": r["run_id"],
                "execution": r["status"],
                "assessment": (r["assessment"] or {}).get(
                    "status", "unavailable"
                ),
                "assessment_revision": (r["assessment"] or {}).get("revision"),
                "raw_accepted": r["raw"].get("accepted"),
                "behavior_passed": r["raw"]
                .get("score", {})
                .get("behavior_passed"),
                "completed": r["raw"].get("completed"),
                "calls": r["raw"].get("usage", {}).get("calls"),
                "total_tokens": r["raw"].get("usage", {}).get("total_tokens"),
                "cost": r["raw"].get("usage", {}).get("monetary_cost"),
            }
            for r in batch["runs"]
        ]
        if format == "csv":
            output = StringIO(newline="")
            writer = csv.DictWriter(
                output, fieldnames=list(rows[0]) if rows else ["run_id"]
            )
            writer.writeheader()
            writer.writerows(rows)
            return output.getvalue()
        if format != "md":
            raise ValueError("仅支持 json / csv / md")
        labels = {
            "passed": "通过",
            "failed": "未通过",
            "pending_review": "待复核",
            "unavailable": "无法判定",
        }
        counts = {
            key: sum(r["assessment"] == key for r in rows) for key in labels
        }
        lines = [
            f"# {batch['name']}",
            "",
            f"批次：{batch_id}；执行状态：{batch['status']}。",
            "",
            f"样本共 {len(rows)} 次运行；"
            + "、".join(f"{labels[k]} {v}" for k, v in counts.items())
            + "。",
            "待复核和无法判定不计通过或失败；费用未知时保留空值。",
            "",
            "| 任务 | 版本 | 次数 | 总验收 | 行为检查 | 最终答复 | 请求 | token |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for row in rows:
            lines.append(
                "| "
                + " | ".join(
                    str(v) if v is not None else "未知"
                    for v in (
                        row["case_id"],
                        row["variant"],
                        row["repeat"],
                        labels[row["assessment"]],
                        row["behavior_passed"],
                        row["completed"],
                        row["calls"],
                        row["total_tokens"],
                    )
                )
                + " |"
            )
        return "\n".join(lines) + "\n"
