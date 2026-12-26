"""核对离线批次的逐请求记录。缺少令牌统计的请求不能解释为零成本。"""

from __future__ import annotations

import math

TOKENS = ("input_tokens", "output_tokens", "cache_read_input_tokens")


def duration(value) -> float:
    if type(value) not in {float, int} or not 0 <= value < math.inf:
        raise ValueError("耗时必须是有限的非负数")
    return value


def costs(row, calls, *, stages=None) -> dict:
    if type(row["requests"]) is not int or row["requests"] != len(calls):
        raise ValueError("请求数与明细不符")
    for call in calls:
        if type(call["number"]) is not int or call["number"] < 1:
            raise ValueError("无效的请求编号")
        if "seconds" in call:
            duration(call["seconds"])
        if any(type(call.get(k, 0)) is not int or call.get(k, 0) < 0 for k in TOKENS):
            raise ValueError("用量无效")
    tokens = {key: sum(c.get(key, 0) for c in calls) for key in TOKENS}
    if "usage" in row and (
        row["usage"] != tokens or any(type(v) is not int for v in row["usage"].values())
    ):
        raise ValueError("用量总数与逐请求记录不符")
    elapsed = duration(row["elapsed"]) if "elapsed" in row else None
    if stages is not None:
        recorded = round(sum(duration(s["elapsed"]) for s in stages), 2)
        if elapsed is not None and recorded != elapsed:
            raise ValueError("累计耗时与各阶段记录不符")
        elapsed = recorded
    return {
        **tokens,
        "usage_missing": sum(
            "input_tokens" not in c or "output_tokens" not in c for c in calls
        ),
        "elapsed": elapsed,
    }


def collaboration(rows):
    """按记录统计调查与复核的交接，离线复判不把行引用视作正确结论。"""
    if any("coordination" not in row for row in rows):
        return None
    workers = [w for row in rows for w in row["coordination"]["workers"]]
    for item in workers:
        count = item.get("verified_findings", 0)
        if (
            type(count) is not int
            or not 0 <= count <= 5
            or (count and item["status"] != "completed")
        ):
            raise ValueError("子任务的行引用数与交接状态不符")
    reviews = [w for w in workers if w["role"] == "review"]
    return {
        "workers": len(workers),
        "completed": sum(w["status"] == "completed" for w in workers),
        "findings": sum(w.get("verified_findings", 0) for w in workers),
        "reviews": len(reviews),
        "reviews_completed": sum(w["status"] == "completed" for w in reviews),
    }
