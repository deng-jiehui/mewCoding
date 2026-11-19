"""验证官方评分器的参考补丁与无修复对照，不运行求解模型。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mewcode.evaluation.cases import load_cases  # noqa: E402
from mewcode.evaluation.model import utc_now  # noqa: E402
from mewcode.evaluation.swebench import (  # noqa: E402
    calibration_status, write_json,
)
from mewcode.evaluation.swebench_runtime import grade_patch  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT / ".mewcode/evaluation")
    parser.add_argument("--instance-ids", nargs="+")
    args = parser.parse_args()
    dataset = args.root / "datasets/swebench-lite"
    cases = load_cases("swebench-lite", dataset_root=args.root / "datasets")
    if args.instance_ids:
        selected = set(args.instance_ids)
        if selected - {c.case_id for c in cases}:
            raise ValueError("指定题目不属于当前小样本")
        cases = [c for c in cases if c.case_id in selected]
    if not cases:
        raise ValueError("没有已装配的题目")
    output = args.root / "checks" / ("swebench-linux-" + uuid4().hex[:10])
    output.mkdir(parents=True, exist_ok=False)
    status_path = dataset / "verification.json"
    previous = json.loads(status_path.read_text(encoding="utf-8")) \
        if status_path.is_file() else {}
    verification = {
        # 本轮替换各题结果时，不能改写上一轮摘要中的同一张映射。
        "status": "running", "cases": previous.get("cases", {}).copy(),
        "previous": previous, "directory": str(output.resolve()),
        "model_calls": 0, "started_at": utc_now(), "platform": "Linux",
    }
    write_json(status_path, verification)
    for case in cases:
        private = dataset / "grading" / (case.case_id + ".json")
        row = json.loads(private.read_text(encoding="utf-8"))
        directory = output / case.case_id
        directory.mkdir()
        gold = directory / "gold.patch"
        gold.write_text(row["patch"], encoding="utf-8", newline="\n")
        empty = directory / "empty.patch"
        empty.write_bytes(b"")
        image = case.judge["image"]
        scores = {}
        for name, patch in (("gold", gold), ("no_patch", empty)):
            print(f"{case.case_id}: {name}", flush=True)
            scores[name] = grade_patch(
                private, patch, directory / name, image["image_id"],
                harness_image=image["harness_image_id"],
            )
        result = {
            "status": calibration_status(scores["gold"], scores["no_patch"]),
            "case_sha256": case.sha256,
            "gold_resolved": scores["gold"]["behavior_passed"],
            "no_patch_resolved": scores["no_patch"]["behavior_passed"],
            "gold_checks": len(scores["gold"]["checks"]),
            "no_patch_checks": len(scores["no_patch"]["checks"]),
            "errors": {k: v["judge_error"] for k, v in scores.items()
                       if v.get("judge_error")},
            "directory": str(directory.resolve()), "model_calls": 0,
        }
        verification["cases"][case.case_id] = result
        write_json(status_path, verification)
        print(json.dumps(result, ensure_ascii=False), flush=True)
    verification["status"] = (
        "passed" if all(v["status"] == "passed" for v in verification["cases"].values())
        else "invalid"
    )
    verification["ended_at"] = utc_now()
    write_json(status_path, verification)
    write_json(output / "verification.json", verification)
    if verification["status"] != "passed":
        raise SystemExit("官方评分校验未通过；原始记录已保存，不计入模型成绩")


if __name__ == "__main__":
    main()
