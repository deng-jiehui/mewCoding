"""按归档清单批量复判和生成离线报告，不调用模型。"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

from . import (
    continuity,
    frames,
    issue_examples,
    replay_verified,
    report,
    research_trial,
    retention,
    sites,
)
from .dashboard import Table, render
from .freeze import evaluator_digest
from .scoring import InfrastructureError


def _child(root: Path, name: str) -> Path:
    if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9][\w.-]{0,119}", name):
        raise ValueError("需要单层归档名")
    path = (root / name).resolve(strict=True)
    if path.parent != root:
        raise ValueError("归档越界")
    return path


def _changes(row):
    titles = {
        "missing": "缺失",
        "preserved": "保留",
        "fixed": "修复",
        "resolved": "全部通过",
        "exit_code": "退出码",
        "timed_out": "超时",
        "failed_tests": "未通过",
        "invalid_tests": "无效",
    }
    return (
        "，".join(
            f"{titles.get(key, key)} {values['recorded']} → {values['replayed']}"
            for key, values in row.get("differences", {}).items()
        )
        or "一致"
    )


def _verified(label, note, pair):
    before, after = pair["before"], pair["after"]
    sides = (before, after)
    rows = [
        (title, *(s[k] for s in sides))
        for title, k in (
            ("全部测试通过", "resolved"),
            ("通过且按时交付", "accepted"),
            ("有补丁的任务", "with_patch"),
            ("目标修复总数", "fixed"),
            ("原有行为保留数", "preserved"),
            ("模型请求", "requests"),
            ("输入令牌", "input_tokens"),
            ("输出令牌", "output_tokens"),
            ("未回报用量的请求", "usage_missing"),
            ("缺失测试", "missing"),
        )
    ]
    rows.append(
        (
            "耗时（秒）",
            *(s["elapsed"] if s["elapsed"] is not None else "未记录" for s in sides),
        )
    )

    def handoff(side, field, count):
        team = side.get("collaboration")
        if team is None:
            return "未记录"
        if not count:
            return team[field]
        return f"{team[field]} / {team[count]}" if team[count] else "未启动"

    for title, field, count in (
        ("调查与复核正常结束", "completed", "workers"),
        ("复核正常结束", "reviews_completed", "reviews"),
        ("核实的行引用", "findings", None),
    ):
        rows.append((title, *(handoff(s, field, count) for s in sides)))
    for a, b in zip(before["cases"], after["cases"], strict=True):
        name = a["case_id"]
        for title, key, total in (
            ("目标修复", "fixed", "fail_to_pass"),
            ("原有行为", "preserved", "pass_to_pass"),
        ):
            rows.append(
                (name + " · " + title, *(f"{s[key]} / {s[total]}" for s in (a, b)))
            )
        rows.append((name + " · 终态", a["stop_reason"], b["stop_reason"]))
        if a.get("differences") or b.get("differences"):
            rows.append((name + " · 首判 → 复判", _changes(a), _changes(b)))
        rows.append(
            (name + " · 修改文件数", *(len(s["changed_files"]) for s in (a, b)))
        )
        if a.get("timed_out") or b.get("timed_out"):
            rows.append(
                (
                    name + " · 超时",
                    *("、".join(s.get("timed_out", [])) or "无" for s in (a, b)),
                )
            )
    return Table(
        label,
        f"{before['model']}。{note} 以下为本次复判，使用本地镜像和原仓库测试。每题只计一次。",
        ("指定版本", "对照", "实验"),
        rows,
    )


def _examples(label, note, result):
    rows = []
    for name, entry in result.items():
        for batch, values in (
            ("初始仓库", entry["base"]),
            ("参考补丁", entry["reference"]),
            *entry["batches"].items(),
        ):
            rows.append(
                (
                    name,
                    batch,
                    f"{values['passed']} / {values['total']}",
                    "完整" if values["complete"] else "存在未判项",
                )
            )
    return Table(
        label,
        "事后诊断，仅复现题面示例。不能代替仓库目标测试，不计入正式得分。" + note,
        ("任务", "补丁来源", "通过 / 检查", "执行记录"),
        rows,
    )


def _learning(label, note, replay):
    sides = [replay[key]["scores"] for key in ("off", "on")]
    rows = [
        (name, *(s[key] for s in sides))
        for name, key in (
            ("按时交付轮数", "delivered"),
            ("格式命中", "formats"),
            ("未重复说明时命中格式", "implicit_format"),
            ("未重复说明时格式与交付均通过", "implicit_delivered"),
            ("模型请求", "requests"),
        )
    ]
    rows.append(("最终通过检查", *(f"{s['passed']} / {s['total']}" for s in sides)))
    for title, field in (
        ("经验出现轮次", "skill_seen"),
        ("偏好出现轮次", "preference_seen"),
    ):
        rows.append((title, *("、".join(map(str, s[field])) or "无" for s in sides)))
    return Table(
        label,
        f"{note} 每组 8 个独立会话，{sides[0]['formats_total']} 个格式要求，"
        f"其中 {sides[0]['implicit_total']} 次未重复说明要求。观察到经验不等于执行正确。",
        ("跨会话", "关闭学习", "开启学习"),
        rows,
    )


def _retention(label, note, result):
    rows = []
    for group, counts in result["groups"].items():
        problems = [
            row["id"].partition("/")[2]
            for row in result["results"]
            if row["id"].startswith(group + "/") and not row["passed"]
        ]
        rows.append(
            (
                group,
                f"{counts['passed']} / {counts['total']}",
                "、".join(problems) or "无",
            )
        )
    return Table(
        label,
        f"{note} {result['events']} 个合成事件，{result['total']} 个探针。"
        "仅记录状态和提示是否符合预期，不调用模型或执行命令。",
        ("跨会话状态", "命中", "未通过的探针"),
        rows,
    )


def _sites(label, note, result):
    rows = []
    for key, side in (("before", "对照"), ("after", "实验")):
        record = result[key]
        score = record["score"]
        for name, mode in (("singles", "单问"), ("groups", "三问")):
            part = score[name]
            rows.append(
                (
                    f"{side} {record['commit']} · {mode}",
                    f"{part['first']}/{part['total']}",
                    f"{part['top3']}/{part['total']}",
                    f"{part['top6']}/{part['total']}",
                    f"{part['mrr']:.3f}",
                    f"{part['complete']}/{len(part['ranks'])}",
                    f"{score['warnings']}/{len(score['rows'])}",
                )
            )
    return Table(
        label,
        f"{note} 全部查询使用相同的上游响应回放。告警列按有告警的请求计，"
        "涵盖该版本单问和三问合计的 16 次后端请求。",
        ("版本与方式", "首位", "前三", "前六", "MRR@6", "完整组", "告警"),
        rows,
    )


def _web(label, note, result):
    return Table(
        label,
        note + " 两段虚构对话。检索索引和网页固定，模型、服务和数据库实际运行。"
        "复判使用保存的答案和可见来源，不评估公网覆盖率。",
        ("检索追问", "结果"),
        [
            ("四轮都通过", f"{result['complete']} / {result['dialogs']}"),
            ("通过轮数", f"{result['passed']} / {result['turns']}"),
            ("追问通过", f"{result['followups']} / 6"),
            ("正确说明无法确认", f"{result['unanswered_correct']} / 2"),
            ("目标材料送达模型", f"{result['retrieved']} / {result['facts']}"),
            ("事实与来源匹配", f"{result['supported']} / {result['facts']}"),
            ("同名用户跨租户隔离", f"{result['isolated']} / {result['dialogs']}"),
            ("模型请求", result["requests"]),
            ("检索查询", result["queries"]),
        ],
    )


def _frames(label, note, result):
    def fraction(key, total):
        return f"{result[key]} / {result[total]}"

    return Table(
        label,
        note + " 英文维基实网子集。严格通过需同时匹配短答案，并在正文引用两篇标注页。"
        "页面命中不能证明每个推理步骤都正确。",
        ("FRAMES 子集", "结果"),
        [
            ("严格通过", fraction("passed", "total")),
            ("短答案匹配", fraction("exact", "total")),
            ("参考页召回", fraction("retrieved", "references")),
            ("参考页被引用", fraction("cited", "references")),
            ("检索完全不可用的题数", result["unavailable"]),
            ("模型请求", result["requests"]),
            ("百科请求", result["web_calls"]),
        ],
    )


def build(
    root: Path, output: Path, *, data=None, long_data=None, frames_data=None
) -> bool:
    root = root.resolve(strict=True)
    manifest = json.loads(_child(root, "study.json").read_text("utf8"))
    trials = manifest["trials"]
    if manifest["schema"] != 1 or not trials:
        raise ValueError("不支持的报告版本或空清单")
    output.mkdir(exist_ok=False, parents=True)
    coding, checks, replays = {}, {}, []
    baseline, verified = {}, {}
    panels, tables, differences = [], [], []

    def archive(name):
        if name not in coding:
            batch = report.read_batch(_child(root, name))
            if batch.manifest["evaluator_sha256"] != evaluator_digest():
                raise ValueError("原创任务的评测器与本地版本不符")
            coding[name] = batch
        return coding[name]

    for item in trials:
        kind, label, note = item["kind"], item["label"], item.get("note", "")
        if not isinstance(label, str) or not isinstance(note, str) or not label.strip():
            raise ValueError("缺少报告标题")
        print("复判", label, flush=True)
        if kind == "coding":
            left, right = item["before"], item["after"]
            if isinstance(left, str) and isinstance(right, str):
                left, right = [left], [right]
            if (
                not isinstance(left, list)
                or not isinstance(right, list)
                or not all(isinstance(n, str) for n in left + right)
                or len(left) != len(right)
            ):
                raise ValueError("批次名必须成对提供")
            inputs = list(zip(left, right, strict=True))
            result = report.compare_series(
                [(archive(a), archive(b)) for a, b in inputs]
            )
            for name in left + right:
                if name not in checks:
                    checks[name] = report.regrade(coding[name], baseline=baseline)
            origins = {key: (a, b) for a, b in inputs for key in coding[a].rows}
            for pair in result["pairs"]:
                project = pair["case_id"]
                a, b = origins[project]
                pair["initial"] = {
                    "before": checks[a]["initial"][project],
                    "after": checks[b]["initial"][project],
                }
            ok = all(checks[name]["identical"] for name in left + right)
            panels.append({**result, "label": label, "note": note})
        elif kind == "verified":
            first = _child(root, item["before"])
            second = _child(root, item["after"])
            policy = replay_verified.metadata(first)["policy_version"]
            source = long_data if policy.startswith("swe-verified-long-") else data
            if not source:
                raise ValueError("缺少公开仓库数据目录")
            result = replay_verified.compare(first, second, source, cache=verified)
            ok = result["identical"]
            tables.append(_verified(label, note, result))
        elif kind == "examples":
            names = item["batches"]
            if not long_data or not isinstance(names, list) or not names:
                raise ValueError("诊断必须指定仓库数据及补丁批次")
            record = json.loads(_child(root, item["archive"]).read_text("utf8"))
            if record["schema"] != "public-issue-examples-1":
                raise ValueError("诊断格式不符")
            result = issue_examples.run(long_data, [_child(root, n) for n in names])
            ok = result == record["examples"] and all(
                trial["complete"]
                for entry in result.values()
                for trial in (
                    entry["base"],
                    entry["reference"],
                    *entry["batches"].values(),
                )
            )
            tables.append(_examples(label, note, result))
        elif kind == "continuity":
            result = continuity.replay(_child(root, item["archive"]))
            ok = all(group["identical"] for group in result.values())
            tables.append(_learning(label, note, result))
        elif kind == "retention":
            archive_dir = _child(root, item["archive"])
            record = json.loads(_child(archive_dir, "results.json").read_text("utf8"))
            result = retention.regrade(record)
            ok = True
            tables.append(_retention(label, note, result))
        elif kind == "frames":
            if not frames_data:
                raise ValueError("缺少 FRAMES test.tsv 路径")
            result = frames.replay(_child(root, item["archive"]), frames_data)
            ok = True
            tables.append(_frames(label, note, result))
        elif kind == "sites":
            record = json.loads(_child(root, item["archive"]).read_text("utf8"))
            result = sites.compare(record, item["left"], item["right"])
            ok = True
            tables.append(_sites(label, note, result))
        elif kind == "research":
            result = research_trial.replay(_child(root, item["archive"]))
            ok = True
            tables.append(_web(label, note, result))
        else:
            raise ValueError("未知评测类型")
        if not ok:
            differences.append(label)
        replays.append({"trial": item, "result": result, "identical": ok})
    notice = ""
    if differences:
        notice = (
            "复判不一致或存在未判分任务，请核对 verification.json。"
            "原创题展示原始分数，真实仓库展示本次复判。涉及 " + "、".join(differences)
        )
    report_json = {"identical": not differences, "snapshots": checks, "trials": replays}
    (output / "verification.json").write_text(
        json.dumps(report_json, ensure_ascii=False, indent=2), encoding="utf8"
    )
    (output / "report.html").write_text(
        render(panels, tables=tables, notice=notice, trials=replays), encoding="utf8"
    )
    return not differences


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="含 study.json 的受信任本地归档")
    parser.add_argument("--output", type=Path, required=True, help="新报告目录")
    parser.add_argument("--data", type=Path, help="Django 数据目录")
    parser.add_argument("--long-data", type=Path, help="超过四小时的仓库数据目录")
    parser.add_argument(
        "--frames-data", type=Path, help="公开 FRAMES test.tsv 的本地路径"
    )
    args = parser.parse_args()
    try:
        ok = build(
            args.root,
            args.output,
            data=args.data,
            long_data=args.long_data,
            frames_data=args.frames_data,
        )
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        InfrastructureError,
        subprocess.SubprocessError,
    ) as exc:
        parser.error(str(exc))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
