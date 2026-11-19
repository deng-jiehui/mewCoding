"""从既有任务轨迹补充分项报告，不改原始成绩或创建模型请求。"""

import json
from pathlib import Path

from mewcode.context.evidence import EvidenceStore
from scripts.skill_eval_cases import (
    digest, load_cases, score_triage, write_json,
)


def write_diagnostic_supplement(output: Path) -> dict:
    output = Path(output).resolve()
    original = output / "comparison.json"
    original_bytes = original.read_bytes()
    report = json.loads(original_bytes)
    cases = {case.case_id: case for suite in ("v1", "v2")
             for case in load_cases(suite=suite)}
    details = []
    for row in report["runs"]:
        if row["skill"] != "failure-triage":
            continue
        case = cases[row["case_id"]]
        if case.sha256 != row["case_sha256"]:
            raise ValueError("当前题目与原批次指纹不一致，不能重解释旧轨迹")
        directory = output / row["artifact_path"]
        session = f"{case.case_id}-{row['group']}-{row['repeat']}"
        evidence = EvidenceStore(Path(row["workspace"]), session, "main")
        answer = (directory / "answer.md").read_text(encoding="utf-8")
        score = score_triage(answer, case, evidence)
        if score["behavior_passed"] != row["score"]["behavior_passed"]:
            raise ValueError("分项解释改变了原行为验收，需要单独复核")
        details.append({
            "case_id": case.case_id, "group": row["group"],
            "repeat": row["repeat"], "artifact_path": row["artifact_path"],
            "original_accepted": row["accepted"],
            "original_diagnosis": row["score"]["diagnosis"],
            "category": score["category"],
            "category_correct": score["category_correct"],
            "evidence_valid": score["evidence_valid"],
            "evidence_error": score.get("judge_error"),
        })
    summary = {}
    for group in sorted({row["group"] for row in details}):
        selected = [row for row in details if row["group"] == group]
        summary[group] = {
            "total": len(selected),
            "category_correct": sum(row["category_correct"] is True
                                    for row in selected),
            "category_unverified": sum(row["category_correct"] is None
                                       for row in selected),
            "evidence_valid": sum(row["evidence_valid"] for row in selected),
            "original_accepted": sum(row["original_accepted"]
                                     for row in selected),
        }
    supplement = {
        "kind": "diagnostic-category-evidence-breakdown",
        "post_hoc": True, "original_scores_preserved": True,
        "original_report_sha256": digest(original_bytes),
        "model_calls_added": 0, "summary": summary, "details": details,
    }
    lines = ["# 诊断类别与证据分项", "",
             "经用户确认，仅解释已有结果，不修改原始报告、总验收或轨迹。",
             "类别按最终回答统计，证据按原约定读取、探测与真实引用核验；"
             "类别正确不代表证据验收通过。",
             "", "| 组 | 类别正确/任务 | 类别未评定 | 证据验收/任务 | "
             "原总验收/任务 |", "| --- | --- | --- | --- | --- |"]
    for group, item in summary.items():
        total = item["total"]
        lines.append(f"| {group} | {item['category_correct']}/{total} | "
                     f"{item['category_unverified']} | "
                     f"{item['evidence_valid']}/{total} | "
                     f"{item['original_accepted']}/{total} |")
    lines.extend(["", "引用不存在或不满足原约定时仍不能通过证据验收，"
                  "不会自动纠正模型写错的 ID。",
                  "本报告只读取已有回答与证据，没有新增模型调用，"
                  "不作为独立实验或效果提升。", ""])
    if original.read_bytes() != original_bytes:
        raise ValueError("补充统计期间原报告发生变化，停止写入")
    write_json(output / "diagnostic-supplement.json", supplement)
    (output / "diagnostic-supplement.md").write_text(
        "\n".join(lines), encoding="utf-8",
    )
    return supplement
