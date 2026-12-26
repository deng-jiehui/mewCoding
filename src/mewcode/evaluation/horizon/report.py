"""核对同模型、同预算的配对结果，或只用冻结源码与 Docker 离线复判。"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path

from .accounting import collaboration, costs
from .scoring import InfrastructureError, final_verdict, grade, resolve_image
from .suite import select

_LOCKED = (
    "policy_version",
    "split",
    "image",
    "cases",
    "model",
    "endpoint_type",
    "temperature",
    "max_calls",
    "stage_calls",
    "max_tokens",
    "timeout",
    "worker_rounds",
    "connect_retries",
    "evaluator_sha256",
)


@dataclass(frozen=True)
class Batch:
    root: Path
    manifest: dict
    rows: dict


def _load(root: Path, name: str):
    path = (root / name).resolve(strict=True)
    if not path.is_relative_to(root):
        raise ValueError("产物必须位于归档内")
    return json.loads(path.read_text("utf-8"))


def _verify_row(row, manifest, project):
    name = project.name
    group = manifest["group"]
    if (
        row["group"] != group
        or row["artifact_path"] != f"{name}-{group}"
        or row["case_sha256"] != manifest["cases"][name]
        or row["case_sha256"] != project.fingerprint
    ):
        raise ValueError(f"{name} 任务版本或目录与清单不符")
    stages = row["stages"]
    if not 1 <= len(stages) <= 3:
        raise ValueError("交付次数无效")
    for index, stage in enumerate(stages, 1):
        if stage["stage"] != index or len(stage["calls"]) > manifest["stage_calls"]:
            raise ValueError("交付顺序错误或超出单轮预算")
        if group == "lead" and (
            stage["coordination"]["mode"] != "solo"
            or stage["coordination"]["workers"]
            or any(call.get("kind") != "lead" for call in stage["calls"])
        ):
            raise ValueError("单智能体对照中出现了额外模型调用")
        if stage["reason"] == "unavailable":
            if index != len(stages) or stage["checks"] is not None:
                raise ValueError("不可用批次不能带入分数")
            break
        if len(stages) != 3 and stages[-1]["reason"] != "unavailable":
            raise ValueError("缺少阶段，不能参加对照")
        checks = stage["checks"] or []
        if [(c["name"], c["public"]) for c in checks] != [
            (c.name, c.public) for c in project.checks(index)
        ] or any(
            type(c["passed"]) is not bool or type(c["public"]) is not bool
            for c in checks
        ):
            raise ValueError("验收缺失、重复或类型无效")
    calls = [c for s in stages for c in s["calls"]]
    costs(row, calls, stages=stages)
    if any(
        row.get(k) != v
        for k, v in final_verdict(stages).items()
        if k != "acceptance_status"
    ):
        raise ValueError("总分与阶段记录不符")


def read_batch(path: Path) -> Batch:
    root = path.resolve(strict=True)
    manifest = _load(root, "manifest.json")
    if manifest.get("group") not in {"auto", "solo", "lead"} or any(
        k not in manifest for k in _LOCKED
    ):
        raise ValueError("缺少配对所需元数据")
    tasks = select(manifest["split"], list(manifest["cases"]))
    rows = _load(root, "results.json")
    if [r["case_id"] for r in rows] != [p.name for p in tasks]:
        raise ValueError("批次存在漏题、重复或乱序")
    for project, row in zip(tasks, rows):
        _verify_row(row, manifest, project)
    numbers = [c["number"] for row in rows for s in row["stages"] for c in s["calls"]]
    if len(numbers) > manifest["max_calls"] or sorted(numbers) != list(
        range(1, len(numbers) + 1)
    ):
        raise ValueError("请求重复、缺失或超出总预算")
    return Batch(root, manifest, {row["case_id"]: row for row in rows})


def _summary(rows):
    stages = [s for r in rows for s in r["stages"]]
    calls = [c for s in stages for c in s["calls"]]
    team = collaboration(stages)
    final = [c for r in rows for c in r["stages"][-1]["checks"]]
    hidden = [c for c in final if not c["public"]]
    all_hidden = [c for s in stages for c in s["checks"] if not c["public"]]
    transitions = [step for row in rows for step in _timeline(row["stages"])]
    return {
        "previous_passed": sum(s["previous_passed"] for s in transitions),
        "retained": sum(s["retained"] for s in transitions),
        "regressions": sum(len(s["regressed"]) for s in transitions),
        "projects": len(rows),
        "accepted": sum(r["accepted"] for r in rows),
        "final_pass": sum(r["checks_passed"] for r in rows),
        "delivered": sum(r["delivered_stages"] for r in rows),
        "completed": sum(s["reason"] == "completed" for s in stages),
        "stages": len(stages),
        "parallel": sum(s["coordination"]["mode"] == "parallel" for s in stages),
        "passed": sum(c["passed"] for c in final),
        "total": len(final),
        "hidden": sum(c["passed"] for c in hidden),
        "hidden_total": len(hidden),
        "stage_hidden": sum(c["passed"] for c in all_hidden),
        "stage_hidden_total": len(all_hidden),
        "requests": len(calls),
        "retries": sum(bool(c.get("retried")) for c in calls),
        "workers": team["workers"],
        "workers_completed": team["completed"],
        "reviews": team["reviews"],
        "reviews_completed": team["reviews_completed"],
        "findings": team["findings"],
        "elapsed": round(sum(s["elapsed"] for s in stages), 2),
        "usage_missing": sum(
            "input_tokens" not in c or "output_tokens" not in c for c in calls
        ),
        **{
            k: sum(c.get(k, 0) for c in calls)
            for k in ("input_tokens", "output_tokens", "cache_read_input_tokens")
        },
    }


def _stage(stage):
    checks = stage["checks"]
    hidden = [c for c in checks if not c["public"]]
    return {
        "reason": stage["reason"],
        "requests": len(stage["calls"]),
        "passed": sum(c["passed"] for c in checks),
        "total": len(checks),
        "hidden": sum(c["passed"] for c in hidden),
        "hidden_total": len(hidden),
        "delivered": stage["reason"] == "completed"
        and all(c["passed"] for c in checks),
    }


def _timeline(stages):
    """相邻轮次只追踪上轮通过项。下一项目必须清空旧的通过集合。"""
    previous = set()
    for stage in stages:
        passed = {c["name"] for c in stage["checks"] if c["passed"]}
        yield {
            **_stage(stage),
            "previous_passed": len(previous),
            "retained": len(previous & passed),
            "regressed": sorted(previous - passed),
        }
        previous = passed


def compare(before: Batch, after: Batch):
    groups = {before.manifest["group"], after.manifest["group"]}
    if "lead" in groups and (
        groups != {"auto", "lead"}
        or before.manifest["runtime_sha256"] != after.manifest["runtime_sha256"]
    ):
        raise ValueError("单智能体对照只能和同一运行时代码的自动组比较")
    for name in _LOCKED:
        if before.manifest[name] != after.manifest[name]:
            raise ValueError(f"不可比较，{name} 不一致")
    unavailable = []
    pairs = []
    for name, left in before.rows.items():
        right = after.rows[name]
        if left["accepted"] is None or right["accepted"] is None:
            unavailable.append(name)
            continue
        a, b = _summary([left]), _summary([right])
        # 同一任务只在最终快照计一次。阶段统计单列，避免把回归用例算成独立新题。
        first, last = [
            {c["name"] for c in row["stages"][-1]["checks"] if c["passed"]}
            for row in (left, right)
        ]
        a_score, b_score = [
            (r["accepted"], r["delivered"], r["hidden"], r["passed"]) for r in (a, b)
        ]
        pairs.append(
            {
                "case_id": name,
                "before": a,
                "after": b,
                "change": "win"
                if b_score > a_score
                else "loss"
                if b_score < a_score
                else "tie",
                "gained": sorted(last - first),
                "lost": sorted(first - last),
                "stages": [
                    {"before": earlier, "after": later}
                    for earlier, later in zip(
                        _timeline(left["stages"]),
                        _timeline(right["stages"]),
                        strict=True,
                    )
                ],
                "reasons": [
                    [s["reason"] for s in row["stages"]] for row in (left, right)
                ],
            }
        )
    return {
        "conditions": {k: before.manifest[k] for k in _LOCKED},
        "variants": {
            label: {k: batch.manifest[k] for k in ("group", "runtime_sha256")}
            for label, batch in (("before", before), ("after", after))
        },
        "paired": len(pairs),
        "outcomes": {
            label: sum(pair["change"] == change for pair in pairs)
            for label, change in (("wins", "win"), ("ties", "tie"), ("losses", "loss"))
        },
        "unavailable": unavailable,
        "pairs": pairs,
        "attempts": {
            label: sum(r["requests"] for r in batch.rows.values())
            for label, batch in (("before", before), ("after", after))
        },
        "before": _summary([before.rows[p["case_id"]] for p in pairs]),
        "after": _summary([after.rows[p["case_id"]] for p in pairs]),
    }


def compare_series(batches: list[tuple[Batch, Batch]]) -> dict:
    """先独立核对每组请求和参数，再按不同项目汇总，不改写原始预算或请求号。"""
    if not batches:
        raise ValueError("没有可比较的批次")
    if len(batches) == 1:
        return compare(*batches[0])
    reports = [compare(a, b) for a, b in batches]
    common = reports[0]
    cases = {}
    total = 0
    pairs, unavailable = [], []
    selected = {"before": [], "after": []}
    for (first, second), report in zip(batches, reports, strict=True):
        settings = report["conditions"]
        if report["variants"] != common["variants"] or any(
            settings[k] != common["conditions"][k]
            for k in _LOCKED
            if k not in {"cases", "max_calls"}
        ):
            raise ValueError("组间模型、运行版本或验收参数不一致")
        if cases.keys() & settings["cases"].keys():
            raise ValueError("批次出现重复项目")
        if (
            settings["max_calls"]
            != len(settings["cases"]) * 3 * settings["stage_calls"]
        ):
            raise ValueError("组间预算需要按项目和阶段独立锁定")
        cases.update(settings["cases"])
        total += settings["max_calls"]
        pairs.extend(report["pairs"])
        unavailable.extend(report["unavailable"])
        for label, batch in (("before", first), ("after", second)):
            selected[label].extend(batch.rows[p["case_id"]] for p in report["pairs"])
    return {
        "conditions": {**common["conditions"], "cases": cases, "max_calls": total},
        "variants": common["variants"],
        "paired": len(pairs),
        "outcomes": {
            key: sum(r["outcomes"][key] for r in reports) for key in common["outcomes"]
        },
        "attempts": {key: sum(r["attempts"][key] for r in reports) for key in selected},
        "unavailable": unavailable,
        "pairs": pairs,
        **{key: _summary(rows) for key, rows in selected.items()},
    }


def regrade(batch: Batch, *, baseline=None):
    image = batch.manifest["image"]
    if resolve_image(image) != image:
        raise ValueError("复判镜像必须相同")
    tasks = select(batch.manifest["split"], list(batch.rows))
    differences = []
    initial = {}
    cache = {} if baseline is None else baseline
    count = 0
    skipped = []
    for task in tasks:
        row = batch.rows[task.name]
        for stage in row["stages"]:
            index = stage["stage"]
            if stage["checks"] is None:
                skipped.append([task.name, index])
                continue
            files = _load(batch.root, f"{row['artifact_path']}/files-{index}.json")
            if files.keys() != task.files.keys() or any(
                not isinstance(v, str) for v in files.values()
            ):
                raise ValueError("复判文件与任务清单不符")
            replay = grade(files, task.checks(index), image)
            count += 1
            changed = [
                a["name"]
                for a, b in zip(stage["checks"], replay, strict=True)
                if a["passed"] != b["passed"]
            ]
            modified = sorted(k for k in files if files[k] != task.files[k])
            mismatch = sorted(stage["changed"]) != modified
            if changed or mismatch:
                differences.append(
                    {
                        "case_id": task.name,
                        "stage": index,
                        "checks": changed,
                        "files_mismatch": mismatch,
                    }
                )
            if index == 3:
                # 旧行为和碰巧已经满足的需求不应被当作模型新实现的能力。
                key = (task.fingerprint, image)
                if key not in cache:
                    original = grade(task.files, task.checks(3), image)
                    cache[key] = {c["name"] for c in original if c["passed"]}
                previous = cache[key]
                now = {c["name"] for c in replay if c["passed"]}
                initial[task.name] = {
                    "passed": len(previous),
                    "changed_files": modified,
                    "gained": sorted(now - previous),
                    "lost": sorted(previous - now),
                }
    return {
        "identical": not differences and not skipped,
        "stages": count,
        "initial": initial,
        "differences": differences,
        "skipped": skipped,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--compare", type=Path)
    group.add_argument("--regrade", action="store_true")
    parser.add_argument(
        "--html", type=Path, help="输出独立离线配对报告，不覆盖已有文件"
    )
    args = parser.parse_args(argv)
    if args.html and not args.compare:
        parser.error("--html 仅支持配对比较")
    try:
        first = read_batch(args.archive)
        if args.regrade:
            result = regrade(first)
            ok = result["identical"]
        else:
            result = compare(first, read_batch(args.compare))
            ok = bool(result["paired"]) and not result["unavailable"]
            if args.html:
                from .dashboard import render

                page = render([result])
                with args.html.open("x", encoding="utf-8") as stream:
                    stream.write(page)
    except (OSError, ValueError, KeyError, TypeError, InfrastructureError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
