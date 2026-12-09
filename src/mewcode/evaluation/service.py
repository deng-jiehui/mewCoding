"""前端、脚本与后续进化器共用的评测入口。"""

from __future__ import annotations

from pathlib import Path

from .importer import import_batch
from .model import Assessment, LearningFeedback, utc_now
from .store import EvaluationStore


class EvaluationService:
    def __init__(self, root: Path):
        from mewcode.evolution.collector import LearningCollector
        from mewcode.evolution.store import EvolutionStore

        self.store = EvaluationStore(root)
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

    def recover(self):
        batch_ids = {j["batch_id"] for j in self.learning.store.jobs()}
        for batch in self.store.batches():
            if (
                batch["origin"] != "imported"
                and batch["status"] in {"completed", "interrupted", "error"}
            ):
                batch_ids.add(batch["batch_id"])
        # 即使成绩提交后尚未写入任何队列项，也能补齐本地批次。
        for batch_id in batch_ids:
            self.learning.sync_batch(batch_id)
