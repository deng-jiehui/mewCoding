"""纯 HTML 离线对照报告。只展示已核验的统计字段，不向浏览器发送源文件和工具日志。"""

from __future__ import annotations

from dataclasses import dataclass
from html import escape

from .overview import index

_CSS = """
*{box-sizing:border-box}
body{--paper:#f7f8f5;--ink:#152e2b;--muted:#536862;--sea:#006857;--slate:#8695a0;
 --border:#d8e1db;--gain:#00634e;--loss:#983e1d;
 margin:0;background:var(--paper);color:var(--ink);font:15px/1.65 system-ui,"Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1080px;margin:0 auto;padding:36px 30px 64px}
header{display:flex;align-items:center;justify-content:space-between;border-bottom:1px solid #aebfb6;padding-bottom:15px}
header b{letter-spacing:.05em;display:flex;gap:9px;align-items:center}
header b:before{content:"";width:26px;height:20px;background:linear-gradient(to right,var(--sea) 0 25%,transparent 25% 36%,var(--sea) 36% 62%,transparent 62% 73%,var(--sea) 73%);clip-path:polygon(0 65%,36% 65%,36% 32%,73% 32%,73% 0,100% 0,100% 100%,0 100%)}
small, .muted{color:var(--muted);font-size:13px}
h1{font-size:clamp(27px,4.1vw,39px);letter-spacing:-.03em;margin:24px 0 0;line-height:1.25}
h2{font-size:21px;margin:0 0 10px}
p{margin:8px 0}
nav{display:flex;gap:9px;margin:20px 0 26px;flex-wrap:wrap}
a{color:var(--sea);font-weight:600;text-decoration:none}
nav a{padding:6px 13px;border:1px solid #b5cdc0;border-radius:7px;background:#fff;overflow-wrap:anywhere}
a:hover, summary:hover{color:#004e40;background:#eaf6f1}
a:focus-visible,summary:focus-visible{outline:3px solid #bd742d;outline-offset:4px}
section{border-top:1px solid var(--border);padding:26px 0 32px;scroll-margin-top:10px}
.row{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.meta{font-size:13px;color:var(--muted);margin-bottom:12px}
.legend{display:flex;gap:16px;font-size:13px;flex-wrap:wrap}
.key:before{content:"";display:inline-block;width:11px;height:11px;border-radius:2px;background:var(--slate);margin-right:5px}
.key:last-child:before{background:var(--sea)}
.grid,.stagegrid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin:14px 0 20px}
.metric{background:white;border-radius:10px;border:1px solid var(--border);padding:17px 17px 19px}
.metric div{color:var(--muted);font-size:13px}
.metric strong{font-size:26px;line-height:1.3;letter-spacing:-.03em;font-weight:630}
.metric span{display:inline-block;font-size:14px;color:var(--muted);margin:4px 0 9px}
.track{border-radius:8px;overflow:hidden;background:#eef1ef;margin:5px 0 0}
.bar{height:7px;background:var(--sea);display:block;border-radius:8px}
.bar.base{background:var(--slate)}
.sheet{background:white;border:1px solid var(--border);border-radius:12px;padding:18px 22px;margin:16px 0}
table{border-collapse:collapse;width:100%;font-size:14px}
th,td{text-align:right;padding:8px 5px;border-bottom:1px solid #e7ede8;font-weight:400;vertical-align:middle}
thead th{color:var(--muted);font-size:13px}
th:first-child{text-align:left}
tr:last-child td,tbody tr:last-child th{border:0}
td:last-child{font-weight:600}
summary{cursor:pointer;padding:14px 2px}
summary strong{margin:0 10px;font-size:16px;overflow-wrap:anywhere}
summary span{font-size:13px}
summary b{font-size:13px}
details{border-top:1px solid var(--border)}
.flag{padding:3px 9px;border-radius:5px;background:#f1f4f2}
.win,.ok{color:var(--gain)}
.loss,.fail{color:var(--loss)}
h3{font-size:16px;margin:15px 0 9px}
.stagegrid{grid-template-columns:repeat(3,minmax(0,1fr));margin:2px 0 9px}
.round{background:#f4f7f5;border-radius:7px;padding:12px;font-size:13px}
.round div{margin-top:7px}
.round .muted{display:block;font-size:12px}
.delta{padding:4px 0 15px;font-size:14px;overflow-wrap:anywhere}
code,h2,small,.note,.meta,td,th{overflow-wrap:anywhere}
.appendix table{table-layout:fixed}
.appendix th:first-child{width:43%}
.appendix h2{font-size:20px}
.note{margin:0 0 12px;padding:9px 13px;border-left:3px solid #b66d32;background:#fff6e8}
footer{color:var(--muted);font-size:13px;border-top:1px solid var(--border);padding-top:12px}
@media(max-width:770px){main{padding:23px 16px}.grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:9px}
 .metric{padding:12px}.metric strong{font-size:22px}.sheet{padding:12px}.stagegrid{grid-template-columns:1fr}
 table{font-size:13px}th,td{padding:6px 2px}summary strong{margin:0 5px}summary span.desc{display:block;margin:6px 0 0 18px}h2{font-size:19px}}
.digest{padding:20px 0}
.digest .sheet{padding:10px 18px;margin-bottom:0}
.digest th:first-child{width:35%}
.digest td{font-size:13px}
.digest tbody a:hover{text-decoration:underline}
.digest tbody tr:hover{background:#f3f8f4}
.drift{display:block;font-size:12px;color:var(--loss)}
.back{display:block;width:max-content;padding:6px 0 12px;margin-left:auto;font-size:13px}
@media(max-width:850px){
 .digest table,.digest tbody{display:block}
 .digest .sheet{padding:6px 12px}
 .digest thead{position:absolute;clip-path:inset(50%);width:1px;height:1px;overflow:hidden}
 .digest tr{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:4px 9px;border-bottom:1px solid var(--border);padding:10px 0}
 .digest tr:last-child{border:0}
 .digest th:first-child{grid-column:1/-1;width:auto;padding:0 0 6px;font-size:14px}
 .digest tbody td,.digest tbody th{text-align:left;border:0}
 .digest tbody td{padding:2px 0 5px}
 .digest td:before{content:attr(data-label);color:var(--muted);font-weight:400;display:block;font-size:12px}
}
@media print{.back{display:none}body{background:white}nav{display:none}section,.sheet{break-inside:avoid}details>*{display:block}}
"""

_STATUS = {
    "completed": "正常结束",
    "budget": "预算耗尽",
    "error": "执行错误",
    "truncated": "输出截断",
    "max_iterations": "达到轮数限制",
    "timeout": "超时",
    "verification_failed": "验证失败",
    "verification_skipped": "验证跳过",
    "cancelled": "中断",
}
_TITLE = {
    "inventory": "库存与事务",
    "telemetry": "遥测分窗",
    "routes": "路径规划",
    "invoice": "结算与退货",
    "scheduler": "并发调度",
    "catalog": "多租户目录",
    "notebook": "文档编译",
    "patchset": "代码编辑器",
}


def _metric(title, number, limit, before, after):
    x, y = before[number], after[number]
    cap = after[limit] if limit else max(x, y)
    suffix = f" / {cap}" if limit else ""

    def bar(n, style):
        ratio = 100 * n / cap if cap else 0
        return f'<div class="track"><i class="bar {style}" style="width:{ratio:.3f}%"></i></div>'

    return (
        f'<div class="metric"><div>{title}</div><strong>{y:,}</strong><small>{suffix}</small>'
        f"<br><span>对照 {x:,}{suffix}</span>{bar(x, 'base')}{bar(y, '')}</div>"
    )


def _stage(side, item):
    reason = escape(_STATUS.get(item["reason"], item["reason"]))
    result = "全过" if item["delivered"] else reason
    style = "ok" if item["delivered"] else "fail"
    retained = ""
    if item.get("previous_passed"):
        retained = f'<span class="muted">上轮通过 {item["previous_passed"]} 项，保留 {item["retained"]} 项</span>'
    if item.get("regressed"):
        lost = escape("、".join(item["regressed"]))
        retained += f'<span class="fail">本轮回退　{lost}</span>'
    return (
        f'<div>{side} <b class="{style}">{item["passed"]}/{item["total"]} · {result}</b>'
        f'<span class="muted">隐藏 {item["hidden"]}/{item["hidden_total"]} · {item["requests"]} 次请求</span>{retained}</div>'
    )


def _pair(pair, opened):
    a, b = pair["before"], pair["after"]
    label = {"win": "改善", "tie": "持平", "loss": "下降"}[pair["change"]]
    tag = f'<b class="flag {pair["change"]}">{label}</b>'
    title = escape(_TITLE.get(pair["case_id"], ""))
    rounds = "".join(
        f'<div class="round"><b>第 {i} 轮</b>{_stage("对照", s["before"])}{_stage("实验", s["after"])}</div>'
        for i, s in enumerate(pair["stages"], 1)
    )
    start = ""
    if initial := pair.get("initial"):
        parts = [f"起始代码通过 {initial['before']['passed']} 项"]
        for label, side in (("对照", "before"), ("实验", "after")):
            change = initial[side]
            delta = (
                f"新增 {len(change['gained'])} 项，丢失 {len(change['lost'])} 项"
                if change["changed_files"]
                else "代码未变"
            )
            parts.append(f"{label}组{delta}")
        start = '<p class="muted">' + "。".join(parts) + "。</p>"
    gained = escape("、".join(pair["gained"]) or "无")
    lost = escape("、".join(pair["lost"]) or "无")
    return (
        f"<details{' open' if opened else ''}><summary>{tag}<strong>{title}</strong>"
        f"<span>{escape(pair['case_id'])}</span>"
        f'<span class="desc">　最终 {a["passed"]} → {b["passed"]} / {b["total"]}　请求 {a["requests"]} → {b["requests"]}</span></summary>'
        f'<div class="stagegrid">{rounds}</div>{start}'
        f'<div class="delta"><div><b class="ok">相对对照组新增通过</b>　{gained}</div>'
        f'<div><b class="fail">退化</b>　{lost}</div></div></details>'
    )


def _panel(report, idx):
    conditions = report["conditions"]
    name = escape(conditions["model"])
    if report.get("label"):
        name = escape(report["label"]) + " · " + name
    a, b = report["before"], report["after"]
    split = {"dev": "开发集", "holdout": "保留集", "transfer": "迁移集"}[
        conditions["split"]
    ]
    missing = report["unavailable"]
    warning = ""
    if report.get("note"):
        warning = f'<p class="meta">{escape(report["note"])}</p>'
    if missing:
        warning += f'<p class="note">环境不可用，已从两组排除 {escape("、".join(missing))}。全批请求 {report["attempts"]["before"]} → {report["attempts"]["after"]}。</p>'
    if not report["paired"]:
        return f'<section id="result-{idx}"><h2>{name}</h2>{warning}无可比较任务。</section>'
    cards = "".join(
        _metric(label, key, limit, a, b)
        for label, key, limit in (
            ("三轮都按时交付", "accepted", "projects"),
            ("按时交付轮数", "delivered", "stages"),
            ("最终隐藏检查", "hidden", "hidden_total"),
            ("模型请求次数", "requests", None),
        )
    )

    def cell(header, field):
        if field not in a or field not in b:
            return ""
        return f'<tr><th scope="row">{header}</th><td>{a[field]:,}</td><td>{b[field]:,}</td></tr>'

    costs = ""
    if "retained" in a:
        costs = (
            '<tr><th scope="row">保留上轮通过项</th>'
            + "".join(
                f"<td>{side['retained']} / {side['previous_passed']}</td>"
                for side in (a, b)
            )
            + "</tr>"
        )
    costs += "".join(
        cell(label, k)
        for label, k in (
            ("最终通过检查", "passed"),
            ("正常结束轮数", "completed"),
            ("调查与复核总数", "workers"),
            ("调查与复核完成数", "workers_completed"),
            ("其中复核总数", "reviews"),
            ("其中复核完成数", "reviews_completed"),
            ("核实的行引用", "findings"),
            ("输入令牌", "input_tokens"),
            ("输出令牌", "output_tokens"),
            ("未回报用量的请求", "usage_missing"),
            ("其中建连重试", "retries"),
            ("耗时（秒）", "elapsed"),
        )
    )
    pairs = "".join(_pair(pair, i == 0) for i, pair in enumerate(report["pairs"]))
    outcomes = report.get("outcomes")
    summary = ""
    if outcomes:
        summary = (
            f"按项目比较，改善 {outcomes['wins']} 个，持平 {outcomes['ties']} 个，"
            f"下降 {outcomes['losses']} 个。"
        )
    variants = report["variants"]
    hashes = " → ".join(
        escape(v["group"] + " / " + v["runtime_sha256"][:12])
        for v in (variants["before"], variants["after"])
    )
    return f"""<section id="result-{idx}">
    <div class="row"><h2>{name}</h2><div class="legend"><span class="key">对照组</span><span class="key">实验组</span></div></div>
    <div class="meta">{split}　{report["paired"]} 个配对项目　每轮 ≤ {int(conditions["stage_calls"])} 次请求　输出上限 {int(conditions["max_tokens"]):,} 令牌</div>
    {warning}<div class="grid">{cards}</div>
    <div class="sheet"><h2>项目明细</h2><p class="muted">{summary}展开项目查看每轮累计验收。新增通过与退化按最后一份代码计算。</p>{pairs}</div>
    <div class="sheet"><h2>执行与消耗</h2>
    <table><thead><tr><th>配对项目合计</th><th>对照组</th><th>实验组</th></tr></thead><tbody>{costs}</tbody></table></div>
    <small>组别与运行时代码摘要　<code>{hashes}</code></small>
    </section>"""


@dataclass(frozen=True)
class Table:
    label: str
    note: str
    headers: tuple[str, ...]
    rows: list[tuple]

    def panel(self, idx):
        heads = "".join(f'<th scope="col">{escape(h)}</th>' for h in self.headers)
        body = []
        for title, *values in self.rows:
            if len(values) + 1 != len(self.headers):
                raise ValueError("表格列数不一致")
            data = "".join(f"<td>{escape(str(x))}</td>" for x in values)
            body.append(f'<tr><th scope="row">{escape(title)}</th>{data}</tr>')
        return (
            f'<section class="appendix" id="table-{idx}"><h2>{escape(self.label)}</h2>'
            f'<p class="meta">{escape(self.note)}</p><div class="sheet"><table>'
            f"<thead><tr>{heads}</tr></thead><tbody>{''.join(body)}</tbody>"
            "</table></div></section>"
        )


def render(
    reports: list[dict],
    *,
    tables: list[Table] | None = None,
    notice: str = "",
    trials: list[dict] | None = None,
) -> str:
    if not reports and not tables:
        raise ValueError("无报告可展示")
    links = "".join(
        f'<a href="#result-{i}">{escape(r.get("label") or r["conditions"]["model"])}</a>'
        for i, r in enumerate(reports, 1)
    )
    links += "".join(
        f'<a href="#table-{i}">{escape(table.label)}</a>'
        for i, table in enumerate(tables or [], 1)
    )
    summary = back = ""
    if trials and len(trials) >= 5:
        links, summary = index(trials)
        back = '<a class="back" href="#summary">返回总览 ↑</a>'
    body = "".join(_panel(r, i) + back for i, r in enumerate(reports, 1))
    body += "".join(table.panel(i) + back for i, table in enumerate(tables or [], 1))
    warning = f'<p class="note">{escape(notice)}</p>' if notice else ""
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>MewCode · 长任务对照报告</title><style>{_CSS}</style></head>
<body><main><header><b>MewCode</b><small>代码交付评测　/　离线报告</small></header>
<h1>长任务对照报告</h1>
<p class="muted">编程对照使用相同的模型、题目和预算。每轮正常结束且通过当轮全部检查，才算按时交付。</p>
{warning}<nav id="summary" aria-label="实验组别">{links}</nav>{summary}{body}
<footer><p>按完整交付、按时交付轮数、最终隐藏通过数和最终通过总数的顺序比较。正常结束时仍可能有未通过的检查。</p>
<p>令牌按已返回的用量累加。耗时包含模型响应和评分，受网络、排队和缓存影响。行级观察已核对文件、行号与原文，观点仍需复核。</p></footer>
</main></body></html>"""
