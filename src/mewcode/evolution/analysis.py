"""通过评测公开接口准备有限材料，不运行模型或推断根因。"""

from __future__ import annotations

import json
from pathlib import Path

from .model import utc_now


def clipped(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    marker = "\n……中间内容省略，完整材料见来源……\n"
    head = (limit - len(marker)) * 2 // 3
    tail = limit - len(marker) - head
    return text[:head] + marker + text[-tail:], True


def tool_failed(row: dict) -> bool:
    result = row["data"].get("result") or {}
    return bool(result.get("is_error")) or result.get("exit_code") not in {
        None, 0,
    }


def select_tool_windows(rows: list[dict], limit: int = 16) -> list[dict]:
    """按显式事件选择整段邻近记录，不推断根因或命令语义。"""
    if not rows:
        return []
    writes = {
        i for i, row in enumerate(rows)
        if row["data"].get("name") in {"edit_file", "write_file"}
    }
    commands = {
        i for i, row in enumerate(rows)
        if row["data"].get("name") == "run_command"
    }
    errors = [i for i, row in enumerate(rows) if tool_failed(row)]
    candidates = [(max(0, len(rows) - 3), len(rows) - 1)]
    for i in reversed(errors[-4:]):
        change = next((j for j in range(i + 1, min(i + 7, len(rows)))
                       if j in writes), None)
        followup = next((j for j in range(
            (change or i) + 1, min(i + 9, len(rows)),
        ) if j in commands), None)
        end = followup if followup is not None else (
            change if change is not None else min(i + 1, len(rows) - 1)
        )
        candidates.append((max(0, i - 1), end))
    for i in sorted(writes, reverse=True)[:4]:
        before = next((j for j in range(i - 1, max(-1, i - 5), -1)
                       if j in commands), max(0, i - 1))
        after = next((j for j in range(i + 1, min(i + 5, len(rows)))
                      if j in commands), min(i + 1, len(rows) - 1))
        candidates.append((before, after))
    candidates.append((0, min(1, len(rows) - 1)))
    selected = set()
    for start, end in candidates:
        window = set(range(start, end + 1))
        if len(selected | window) <= limit:
            selected |= window
    # 合并相邻窗口；输出用实际时间线 sequence 定位，不能跨省略区间。
    windows = []
    previous = None
    for index in sorted(selected):
        if previous is None or index != previous + 1:
            windows.append({"source_ids": [], "triggers": []})
        window = windows[-1]
        window["source_ids"].append(f"tool-{rows[index]['sequence']}")
        trigger = "failure" if index in errors else (
            "file_write_attempt" if index in writes else None
        )
        if trigger and trigger not in window["triggers"]:
            window["triggers"].append(trigger)
        previous = index
    return windows


def readable_tool(data: dict) -> tuple[str, bool]:
    arguments, args_short = clipped(
        json.dumps(data.get("arguments"), ensure_ascii=False, indent=2), 350,
    )
    result = data.get("result") or {}
    body, body_short = clipped(str(result.get("content", "")), 1200)
    return (
        f"工具：{data.get('name')}\n参数：\n{arguments}\n"
        f"结果：\n{body}\n退出码：{result.get('exit_code')}\n"
        f"工具错误标记：{result.get('is_error')}",
        args_short or body_short,
    )


def prepare_input(collector, job_id: str) -> dict:
    """准备当前可学习修订；每条摘录保留原运行定位与截断标记。"""
    feedback = collector.feedback(job_id)
    job = collector.store.job(job_id)
    run = collector.source.result(job["run_id"], full=False)
    sources, limitations = [], []

    def add(source_id, kind, text, locator, *, limit=1400, truncated=False):
        excerpt, shortened = clipped(text, limit)
        sources.append({
            "source_id": source_id, "kind": kind, "locator": locator,
            "content": excerpt, "truncated": truncated or shortened,
        })

    summary = {
        key: feedback[key] for key in (
            "run_id", "assessment_revision", "assessment", "task",
            "execution", "usage", "failed_checks", "passed_checks",
        )
    }
    add(
        "feedback", "feedback",
        json.dumps(summary, ensure_ascii=False, indent=2),
        {
            "run_id": job["run_id"],
            "assessment_revision": job["assessment_revision"],
        },
        limit=6000,
    )
    rows, after, more = [], 0, True
    while more and after < 1000:
        page = collector.source.timeline(
            job["run_id"], after=after, limit=200, stream="tools",
        )
        rows.extend(
            r for r in page["rows"] if r["data"].get("phase") == "finish"
        )
        more, after = page["has_more"], page["next_cursor"]
    errors = [r for r in rows if tool_failed(r)]
    windows = select_tool_windows(rows)
    selected_ids = {sid for w in windows for sid in w["source_ids"]}
    selected = {
        r["sequence"]: r for r in rows
        if f"tool-{r['sequence']}" in selected_ids
    }
    for sequence, row in sorted(selected.items()):
        data = row["data"]
        result = data.get("result") or {}
        text, truncated = readable_tool(data)
        add(
            f"tool-{sequence}", "tool",
            text,
            {
                "run_id": job["run_id"], "stream": "tools",
                "sequence": sequence, "call_id": data.get("call_id"),
                "evidence_id": result.get("evidence_id"),
            },
            limit=1800, truncated=truncated,
        )
    if not rows:
        limitations.append("未记录可读取的工具结果，不能判断具体执行过程")
    if more or len(selected) < len(rows):
        limitations.append("工具轨迹经过采样，未展示的操作不能视为没有执行")
    for name, kind in (("answer.md", "answer"), ("model.patch", "patch")):
        ref = next(
            (r for r in feedback["source_refs"] if r["name"] == name), None,
        )
        if ref is None:
            continue
        try:
            artifact = collector.source.artifact(
                ref["artifact_id"], limit=4000,
            )
        except (FileNotFoundError, KeyError):
            limitations.append(f"来源 {name} 当前不可读取")
            continue
        add(
            kind, kind, artifact["content"],
            {
                "run_id": job["run_id"], "artifact_id": ref["artifact_id"],
                "name": name, "size": artifact["size"], "offset": 0,
            },
            limit=2000, truncated=artifact["truncated"],
        )
    # 旧导入档的 solved 可能为空；采用已存在的 passed/failed，不另行评分。
    assessment = feedback["assessment"]
    solved = assessment.get("solved")
    if solved is None:
        solved = {"passed": True, "failed": False}.get(assessment["status"])
    outcome = {
        "assessment_status": feedback["assessment"]["status"],
        "solved": solved,
        "delivery_completed": run.get("raw", {}).get("completed"),
        "execution_status": feedback["execution"].get("status"),
        "stop_reason": run.get("raw", {}).get("stop_reason")
        or run.get("stop_reason"),
    }
    labels = {
        True: ("solved", "当前评价：问题已解决"),
        False: ("not_solved", "当前评价：问题未解决"),
        None: ("outcome_unknown", "当前评价：解决结果未知"),
    }
    code, summary_text = labels[solved]
    observations = [{
        "code": code, "summary": summary_text,
        "source_refs": ["feedback"],
    }]
    if outcome["delivery_completed"] is False:
        observations.append({
            "code": "delivery_incomplete", "summary": "运行记录未完成最终交付",
            "source_refs": ["feedback"],
        })
    if errors:
        observations.append({
            "code": "tool_error",
            "summary": f"已读取的工具记录有 {len(errors)} 项错误；是否需要改进待分析",
            "source_refs": [
                f"tool-{r['sequence']}" for r in errors
                if r["sequence"] in selected
            ],
        })
    limitations.append(
        "单个来源族可提出限定范围的待验证假设，不能证明通用规律；"
        "来源可定位不代表语义已验证"
    )
    data = {
        "schema_version": "learning-input-v2", "prepared_at": utc_now(),
        "job_id": job_id, "run_id": job["run_id"],
        "assessment_revision": job["assessment_revision"],
        "source_family": job["source_family"], "outcome": outcome,
        "observations": observations, "sources": sources,
        "coverage": {
            "complete": bool(rows) and not more and len(selected) == len(rows)
            and not any(s["truncated"] for s in sources)
            and len(limitations) == 1,
            "tool_results_scanned": len(rows),
            "tool_results_selected": len(selected),
            "omitted_tool_results": len(rows) - len(selected),
            "windows": windows,
            "has_more_tools": more,
            "excerpt_characters": sum(len(s["content"]) for s in sources),
            "limitations": limitations,
        },
    }
    # 保留选定窗口的事件顺序，超出预算时缩短正文并明确标记截断。
    budget_limited = False
    while len(json.dumps(data, ensure_ascii=False)) > 48000:
        source = max(sources, key=lambda s: len(s["content"]))
        source["content"], _ = clipped(
            source["content"], len(source["content"]) * 3 // 4,
        )
        source["truncated"] = True
        budget_limited = True
    if budget_limited:
        limitations.append("输入预算不足，已缩短来源正文，窗口顺序保留")
        data["coverage"]["complete"] = False
        data["coverage"]["excerpt_characters"] = sum(
            len(s["content"]) for s in sources
        )
    return data


def analysis_directory(store, job_id: str) -> Path:
    # ID 来自队列，仍在构造路径前核对，避免使用外部路径作为结果引用。
    store.job(job_id)
    if Path(job_id).name != job_id or "/" in job_id or "\\" in job_id:
        raise ValueError("非法学习任务 ID")
    return store.root / "learning" / job_id


def load_analysis(store, job_id: str) -> dict | None:
    directory = analysis_directory(store, job_id)
    path = directory / "report.json"
    if not path.is_file():
        return None
    report = json.loads(path.read_text(encoding="utf-8"))
    for name, key in (
        ("input.json", "input"), ("response.json", "response"),
        ("reference-audit.json", "reference_audit"),
    ):
        source = directory / name
        report[key] = (
            json.loads(source.read_text(encoding="utf-8"))
            if source.is_file() else None
        )
    report["raw_response"] = (report["response"] or {}).get("text", "")
    return report
