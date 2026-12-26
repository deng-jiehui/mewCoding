"""同类任务的只读索引。多组可能复用同一批次，不能求和。"""

from collections import defaultdict
from html import escape

_HEADINGS = {
    "coding": ("多轮编程", "完整交付", "按时轮次", "最终隐藏", "模型请求"),
    "verified": ("真实仓库", "解决题数", "按时交付", "目标修复", "原有行为"),
    "continuity": ("跨会话学习", "按时轮次", "格式命中", "未提醒且交付", "模型请求"),
    "retention": ("跨会话状态", "全部探针", "修改与遗忘", "场景切换", "技能验证和复核"),
    "research": ("固定资料检索", "对话完整", "通过轮数", "追问通过", "恰当拒答"),
    "sites": ("目标站点", "单问首位", "单问前三", "三问前三", "完整三问组"),
    "frames": ("联网多跳", "严格通过", "短答案匹配", "标注页召回", "标注页引用"),
    "examples": ("题面示例", "任务数", "补丁份数", "示例结果", "用途"),
}

_NOTES = {
    "coding": "对照 → 实验。各阶段独立计时，同一项目沿用前轮的代码。模型请求只计可配对项目。",
    "verified": "对照 → 实验。按复判显示。完整交付还要求模型在预算内正常结束。每题的验收项数量不同。",
    "continuity": "关闭 → 开启。未提醒且交付要求格式符合此前偏好，并按时通过本轮的所有代码检查。",
    "retention": "重放合成记录，不调用模型。界面显示下一轮能读到哪些偏好和技能，不评价模型是否遵守。",
    "research": "两段四轮对话。恰当拒答指遇到无法证实的内容时说明证据不足。",
    "sites": "对照 → 实验。按子问题核对预先指定的域名。完整组要求三个目标都在前六条中，不评价答案内容。",
    "frames": "严格通过要求短答案匹配，同时引用两篇标注页面。联网检索结果随时间变化。",
    "examples": "只记录题面输入是否能复现。点击查看各份补丁，不并入正式得分。",
}


def _ratio(a, b):
    return f"{a}/{b}" if b else "未配对"


def _pair(kind, entry):
    if kind == "coding":
        return (
            _ratio(entry["accepted"], entry["projects"]),
            _ratio(entry["delivered"], entry["stages"]),
            _ratio(entry["hidden"], entry["hidden_total"]),
            str(entry["requests"]) if entry["projects"] else "未配对",
        )
    if kind == "verified":
        return (
            _ratio(entry["resolved"], len(entry["cases"])),
            _ratio(entry["accepted"], len(entry["cases"])),
            _ratio(entry["fixed"], entry["fail_to_pass"]),
            _ratio(entry["preserved"], entry["pass_to_pass"]),
        )
    return (
        _ratio(entry["delivered"], 8),
        _ratio(entry["formats"], entry["formats_total"]),
        _ratio(entry["implicit_delivered"], entry["implicit_total"]),
        str(entry["requests"]),
    )


def _cells(kind, data):
    if kind in ("coding", "verified", "continuity"):
        sides = (
            [data[key]["scores"] for key in ("off", "on")]
            if kind == "continuity"
            else [data[key] for key in ("before", "after")]
        )
        return [
            " → ".join(row)
            for row in zip(*(_pair(kind, v) for v in sides), strict=True)
        ]
    if kind == "retention":
        selected = ["修改与遗忘", "场景切换", "技能验证和复核"]
        return tuple(
            _ratio(item["passed"], item["total"])
            for item in [data, *(data["groups"][name] for name in selected)]
        )
    if kind == "sites":
        values = []
        for key in ("before", "after"):
            score = data[key]["score"]
            one, group = score["singles"], score["groups"]
            values.append(
                (
                    _ratio(one["first"], one["total"]),
                    _ratio(one["top3"], one["total"]),
                    _ratio(group["top3"], group["total"]),
                    _ratio(group["complete"], len(group["ranks"])),
                )
            )
        return [" → ".join(pair) for pair in zip(*values, strict=True)]
    if kind == "research":
        return (
            _ratio(data["complete"], data["dialogs"]),
            _ratio(data["passed"], data["turns"]),
            _ratio(data["followups"], 6),
            _ratio(data["unanswered_correct"], 2),
        )
    if kind == "frames":
        return (
            _ratio(data["passed"], data["total"]),
            _ratio(data["exact"], data["total"]),
            _ratio(data["retrieved"], data["references"]),
            _ratio(data["cited"], data["references"]),
        )
    return (
        str(len(data)),
        str(sum(len(row["batches"]) for row in data.values())),
        "分项查看",
        "仅诊断",
    )


def index(entries: list[dict]) -> tuple[str, str]:
    groups = defaultdict(list)
    panels = tables = 0
    for entry in entries:
        trial = entry["trial"]
        kind = trial["kind"]
        if kind not in _HEADINGS:
            raise ValueError("未知评测类型")
        if kind == "coding":
            panels += 1
            dest = f"result-{panels}"
        else:
            tables += 1
            dest = f"table-{tables}"
        link = f'<a href="#{dest}">{escape(trial["label"])}</a>'
        if not entry["identical"]:
            link += '<span class="drift">首判有差异或缺失</span>'
        cells = _cells(kind, entry["result"])
        fields = "".join(
            f'<td data-label="{title}">{escape(text)}</td>'
            for title, text in zip(_HEADINGS[kind][1:], cells, strict=True)
        )
        groups[kind].append(f'<tr><th scope="row">{link}</th>{fields}</tr>')
    nav = []
    body = [
        '<p class="muted">点击名称可查看证据和每组明细。部分对照共用同一批任务，各行不相加。</p>'
    ]
    for kind, (title, *fields) in _HEADINGS.items():
        if kind not in groups:
            continue
        nav.append(f'<a href="#summary-{kind}">{title}</a>')
        headers = "".join(f'<th scope="col">{k}</th>' for k in ["评测", *fields])
        body.append(
            f'<section class="digest" id="summary-{kind}"><h2>{title}</h2>'
            f'<p class="meta">{_NOTES[kind]}</p><div class="sheet">'
            f'<table aria-label="{title}"><thead><tr>{headers}</tr></thead>'
            f"<tbody>{''.join(groups[kind])}</tbody></table></div></section>"
        )
    return "".join(nav), "".join(body)
