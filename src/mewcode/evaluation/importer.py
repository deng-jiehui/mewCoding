"""原批次只读导入；原分数、助手复核和新评价相互独立。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .model import Assessment, utc_now


def ident(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:24]


def load_json(path: Path, default=None):
    return (
        json.loads(path.read_text(encoding="utf-8"))
        if path.is_file()
        else default
    )


def register_artifacts(store, run_id: str, directory: Path):
    for artifact in collect_artifacts(run_id, directory):
        store.register_artifact(artifact)


def collect_artifacts(run_id: str, directory: Path) -> list[dict]:
    if not directory.is_dir():
        return []
    directory = directory.resolve()
    artifacts = []
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory)
        if (
            not path.is_file()
            or path.is_symlink()
            or not path.resolve().is_relative_to(directory)
            or set(relative.parts) & {".git", "__pycache__", ".pytest_cache"}
        ):
            continue
        metadata = {}
        if "evidence" in relative.parts and path.suffix == ".json":
            record = load_json(path, {})
            if isinstance(record.get("ref"), dict):
                metadata["evidence"] = record["ref"]
        artifacts.append(
            {
                "artifact_id": ident(run_id, relative.as_posix()),
                "run_id": run_id,
                "name": relative.as_posix(),
                "path": str(path.resolve()),
                "size": path.stat().st_size,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                **metadata,
            }
        )
    return artifacts


def import_batch(store, source: Path) -> dict:
    source = source.resolve()
    results = load_json(source / "results.json")
    if results is None:
        results = load_json(source / "comparison.json")
    if results is None:
        raise ValueError("目录中没有 results.json 或 comparison.json")
    rows = (
        results
        if isinstance(results, list)
        else results.get("runs", results.get("results", []))
    )
    if not rows:
        raise ValueError("批次没有可导入的运行")
    batch_id = "import-" + ident(str(source))
    try:
        return store.batch(batch_id)
    except KeyError:
        pass
    manifest = load_json(
        source / "manifest.json", load_json(source / "plan.json", {})
    )
    review = load_json(source / "review.json", {})
    review_rows = {
        (r.get("case_id"), r.get("group")): r for r in review.get("rows", [])
    }
    batch = {
        "batch_id": batch_id,
        "name": source.name,
        "status": "completed",
        "origin": "imported",
        "created_at": utc_now(),
        "source_path": str(source),
        "manifest": manifest,
        "learning_role": "unassigned",
        "sync": {},
    }
    records, artifacts = [], []
    for index, row in enumerate(rows):
        run_id = ident(
            batch_id, row["case_id"], row["group"], str(row.get("repeat", 1))
        )
        note = review_rows.get((row["case_id"], row["group"]), {})
        relative = row.get("artifact_path") or note.get("artifact_path")
        paths = ([source / relative] if relative else []) + [
            source / row["case_id"] / row["group"] / str(row.get("repeat", 1)),
            source / row["case_id"] / row["group"],
        ]
        paths = [path.resolve() for path in paths]
        if any(not path.is_relative_to(source) for path in paths):
            raise ValueError("运行产物目录必须位于归档内")
        directory = next((p for p in paths if p.is_dir()), paths[-1])
        accepted = row.get("accepted")
        status = (
            "passed"
            if accepted is True
            else "failed"
            if accepted is False
            else "pending_review"
            if "accepted" in row and row.get("acceptance_status") != "unavailable"
            else "unavailable"
        )
        execution_status = row.get("execution_status", "completed")
        if execution_status not in ("completed", "interrupted", "error"):
            execution_status = "completed"
        run = {
            "run_id": run_id,
            "batch_id": batch_id,
            "case_id": row["case_id"],
            "variant": row["group"],
            "repeat": row.get("repeat", 1),
            "status": execution_status,
            "raw": row,
            "review": note,
            "directory": str(directory),
            "source_family": None,
            "learning_role": "unassigned",
            "created_at": utc_now(),
        }
        assessment = Assessment(
            status=status,
            raw_accepted=accepted,
            scorer_version=str(
                manifest.get("policy_version")
                or manifest.get(
                    "diagnostic_policy_version",
                    row.get("diagnostic_policy", "unknown"),
                )
            ),
            reason=row.get("acceptance_status", status),
        ).model_dump()
        records.append({"run": run, "assessment": assessment})
        artifacts.extend(collect_artifacts(run_id, directory))
    return store.import_archive(batch, records, artifacts)
