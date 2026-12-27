"""基于本轮证据核对可机械验证的引用、实体和数值。无法替代语义事实审查。"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from .events import INDEX_DATE as _INDEX_DATE
from .research import Evidence, disagreements

CITE = re.compile(r"\[S(\d+)\]", re.IGNORECASE)
_AFTER = re.compile(
    r"([。！？!?]|\.(?=\s|\[))[ \t]*((?:\[S\d+\][ \t]*)+)", re.IGNORECASE
)
_DATE = re.compile(r"(?<!\d)(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})(?:日)?(?!\d)")
_TIME = re.compile(
    r"(?<![.\d:])(?:(?P<period>凌晨|早上|上午|中午|下午|晚上)\s*)?"
    r"(?P<hour>[01]?\d|2[0-3])"
    r"(?:[:：](?P<minute>[0-5]\d)(?![:：]?\d)"
    r"|[点时](?!间|长|速)(?P<cn_minute>半|[0-5]?\d分)?)"
    r"(?:\s*(?P<ampm>am|pm)\b)?",
    re.IGNORECASE,
)
_LAST_ENTRY = re.compile(
    r"停止入[馆园场院]|最晚入[馆园场院]|last (?:entry|admission)", re.IGNORECASE
)
_NUMBER = re.compile(
    r"(?<!\d)(?:\d+(?:\.\d+)*%|\d+(?:\.\d+){2,}|(?:1\d|20)\d\d|"
    r"\d+(?:\.\d+)?(?:万|亿|千|百|元|人|家|美元|公里|平方|摄氏度|°C|倍|条|个|次)|"
    r"\d+\.\d+)"
    r"(?!\d)"
)
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_+#]*(?:[.-][A-Za-z0-9_+#]+)*")
_LANGUAGES = {
    "python",
    "java",
    "javascript",
    "typescript",
    "rust",
    "golang",
    "kotlin",
    "swift",
    "ruby",
    "scala",
    "php",
    "c++",
    "c#",
    "flask",
    "django",
    "fastapi",
}
_GENERIC = {
    "api",
    "apis",
    "http",
    "https",
    "llm",
    "ai",
    "github",
    "html",
    "json",
    "ui",
    "sql",
}


_EVENTS = {
    "start": r"始建|开工|开建|动工|成立|创立|創立|founded|established|construction began",
    "end": r"落成|建成|完工|竣工|completed|finished",
    "release": r"发布|公布|發佈|發行|推出|released|launched|published",
    "effective": r"实施|生效|施行|effective|came into force",
    "expiry": r"废止|失效|到期|expired|repealed",
}


def _events(text: str) -> dict[str, set[str]]:
    """仅处理能在同一短分句内唯一对应事件和年份的情况。"""
    records: dict[str, set[str]] = {}
    for part in re.split(r"[,，。;；\n]|[.!?]\s+", text):
        if len(part) > 140:
            continue
        years = set(re.findall(r"(?<!\d)(?:1\d{3}|20\d\d)(?!\d)", part))
        if len(years) != 1:
            continue
        actions = [
            key
            for key, pattern in _EVENTS.items()
            if re.search(pattern, part, re.IGNORECASE)
        ]
        if len(actions) == 1:
            records.setdefault(actions[0], set()).update(years)
    return records


def _times(text: str) -> set[str]:
    times = set()
    for match in _TIME.finditer(text):
        if not (
            match["period"] or match["cn_minute"] or match["minute"]
        ) and not re.match(
            r"(?:[分整钟前后开关停入闭至到]|左右|[\W]|$)",
            text[match.end() : match.end() + 2],
        ):
            # “3点建议”不是三点钟。
            continue
        hour = int(match["hour"])
        minute = match["minute"] or match["cn_minute"] or "0"
        period = (match["period"] or match["ampm"] or "").casefold()
        if hour < 12 and period in {"中午", "下午", "晚上", "pm"}:
            hour += 12
        if hour == 12 and period in {"凌晨", "am"}:
            hour = 0
        minute = 30 if minute == "半" else int(minute.rstrip("分"))
        times.add(f"{hour:02d}:{minute:02d}")
    return times


def _last_entry_times(text: str) -> set[str]:
    """仅在单个分句内时间唯一时区分停止入场与闭馆。"""
    times = set()
    for part in re.split(r"[，,。；;（）()\n]|[.!?]\s+", text):
        if len(part) <= 100 and _LAST_ENTRY.search(part):
            found = _times(part)
            if len(found) == 1:
                times.update(found)
    return times


def _introduced(text: str) -> set[str]:
    """文档所在版本不能用来证明 API 首次出现的版本。"""
    versions = set()
    for part in re.split(r"[，,。；;\n]|[.!?]\s+", text):
        if len(part) > 140 or not re.search(
            r"新增|加入|引入|首次支持|(?:added|introduced|new) in\b",
            part,
            re.IGNORECASE,
        ):
            continue
        values = set(re.findall(r"(?<![\d.])\d+\.\d+(?:\.\d+)*", part))
        if len(values) == 1:
            versions.update(values)
    return versions


def _numbers(value: str) -> set[str]:
    times = _times(value)
    value = re.sub(r"(?<=\d),(?=\d{3}\b)", "", value)
    value = re.sub(r"\s+", "", value).replace("％", "%")
    dates = {f"{y}-{int(m)}-{int(d)}" for y, m, d in _DATE.findall(value)}
    short = set(re.findall(r"(?<![\d.])\d{3}(?!\d|\.\d)", value))
    return times | dates | short | set(_NUMBER.findall(value))


def _entities(value: str) -> set[str]:
    return {
        word.casefold()
        for word in _WORD.findall(value)
        if word.casefold() in _LANGUAGES
        or (
            len(word) > 2
            and word.casefold() not in _GENERIC
            and re.search("[A-Z]", word[1:])
        )
    }


def _language_source(project: str, claim: str, sources: list[Evidence]) -> bool:
    """同一份资料要同时对应被问到的项目和实现语言。依赖它的仓库不能作证。"""
    name = project.casefold()
    languages = {w.casefold() for w in _WORD.findall(claim)} & (
        _LANGUAGES | {"go", "c", "dart", "elixir", "lua", "zig", "haskell"}
    )
    languages -= {name, "django", "flask", "fastapi"}
    if not languages:
        return True
    for src in sources:
        if src.host == "github.com":
            parts = urlsplit(src.url).path.strip("/").split("/")
            if len(parts) < 2 or parts[1].casefold().removesuffix(".git") != name:
                continue
            main = re.match(r"仓库主要语言\s+([^\s。]+)", src.excerpt)
            if main and main[1].casefold() not in languages:
                continue
        elif name not in {
            w.casefold() for w in _WORD.findall(src.title)
        } and not re.search(
            rf"(?<![\w.-]){re.escape(name)}\s*(?:是|用|由|采用|使用|is\b|was\b)",
            src.excerpt,
            re.IGNORECASE,
        ):
            # 对标题未点名的站点，要求摘录中能找到明确的实现关系。
            continue
        words = {w.casefold() for w in _WORD.findall(src.title + " " + src.excerpt)}
        if languages <= words:
            return True
    return False


# 只针对明确断言事件或对象不存在的句式。信息不足和“本轮未搜到”可以如实报告。
_ABSOLUTE = re.compile(
    r"不存在|从未|從未|(?:并|並)?(?:没|沒)有任何|"
    r"(?:没有|沒有|未)(?:发生|發生|出现|出現)|"
    r"\b(?:(?:does|do|did) not exist|never (?:happened|occurred|existed)|"
    r"there (?:was|were|is|are) no\b|"
    r"no(?: [a-z][a-z'-]*){1,7} (?:was|were|is|are|has|have|ever|exists?|occurred))\b",
    re.IGNORECASE,
)
_LIMITED = re.compile(
    r"\bno (?:evidence|information|data|sources?|reports?|records?)\b|"
    r"\b(?:found|available) in (?:these|the available|the cited) (?:sources|results)\b|"
    r"(?:本次|本轮|此次)(?:搜索|检索|资料|摘录|结果|查询|所查)(?:中|内)?"
    r"(?:并)?没有任何(?:相关|可靠|可核实的)?(?:证据|依据|资料|信息|内容|报道)",
    re.IGNORECASE,
)


def _unconfirmed_absence(claim: str, excerpts: list[str]) -> bool:
    """绝对否定需在同一条摘录中有直接表述，不能靠多个检索空缺拼接。"""
    for clause in re.split(r"[，,；;：:]", claim):
        phrase = " ".join(clause.casefold().split()).strip(" .。")
        if not _ABSOLUTE.search(phrase) or _LIMITED.search(phrase):
            continue
        witness = re.compile(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])")
        if not any(witness.search(" ".join(s.casefold().split())) for s in excerpts):
            return True
    return False


def issue(text: str, evidence: list[Evidence], *, project: str = "") -> str:
    """只返回程序生成的原因，不把模型猜测的链接和引用内容重新注入。"""
    ids = ["S" + i for i in CITE.findall(text)]
    by_id = {item.id: item for item in evidence}
    if not text.strip() or not ids or any(i not in by_id for i in ids):
        return "缺少本轮有效引用或编号不存在"
    if re.search(r"https?://|\]\(|\[\s*\d+\s*\]", text, re.IGNORECASE) or re.search(
        r"\[\s*S\d+", CITE.sub("", text), re.IGNORECASE
    ):
        return "链接或引用格式不符合要求"
    normalized = _AFTER.sub(r"\2\1", text)
    for clause in re.split(r"[。！？!?\n]|\.\s+", normalized):
        claim = CITE.sub("", clause).strip()
        samples = [by_id["S" + i] for i in CITE.findall(clause)]
        if not claim:
            continue
        if not samples:
            if (
                _unconfirmed_absence(claim, [])
                or _numbers(claim)
                or _entities(claim)
                or (
                    len(claim) >= 16
                    and not claim.endswith(("：", ":"))
                    and not claim.startswith("#")
                )
            ):
                return "有独立事实没有在同一句标注来源"
            continue
        if project and not _language_source(project, claim, samples):
            return "需引用被问到的项目及其主要语言，不能用下游项目的语言作证"
        # 索引把报道日期放在摘录开头时，它不能单独为事件日期作证。
        about_page = re.search(
            r"(?:该文|文章|页面|网页|报道|来源|资料)(?:的)?(?:发布|发表|更新|刊发|日期)"
            r"|(?:该文|文章|页面|网页|报道|资料)于.{1,18}?(?:发布|发表|更新|刊发)"
            r"|\b(?:article|page|source)\s+(?:(?:was|is|last)\s+){0,2}"
            r"(?:dated|published|updated|appeared|date)\b"
            r"|\b(?:publication|update) date of (?:the )?(?:article|page|source)\b",
            claim,
            re.IGNORECASE,
        )
        parts = [
            s.excerpt if about_page else _INDEX_DATE.sub("", s.excerpt) for s in samples
        ]
        source = " ".join(
            f"{s.title} {body}" for s, body in zip(samples, parts, strict=True)
        )
        if _unconfirmed_absence(claim, parts):
            return (
                "所引摘录没有直接支持该否定结论。检索未命中不等于事实不存在，"
                "请核对原文，若依据不足只说明本轮未找到足够资料"
            )
        if _entities(claim) - {w.casefold() for w in _WORD.findall(source)}:
            return "所引资料中没有对应的实体或技术名称"
        excerpts = "。".join(parts)
        added = _introduced(excerpts)
        if added and not _introduced(claim) <= added:
            return "引用的页面版本与功能引入版本不同，请以正文中的引入版本为准"
        admission = _last_entry_times(excerpts)
        if admission and not _last_entry_times(claim) <= admission:
            return "停止入场与闭馆的时间不同，请核对时间对应的事项"
        event_dates = _events(excerpts)
        for event, years in _events(claim).items():
            if event in event_dates and not years <= event_dates[event]:
                return "年份与原文中的事件不对应，请区分起始、完成、发布和生效日期"
        if about_page:
            source += " " + " ".join(s.published or "" for s in samples)
        if _numbers(claim) - _numbers(source):
            return "同句引用无法核对日期、比例、数值或版本号"
    # 跨轮汇总后重新对比，防止补搜中出现的新证据被遗漏。
    mentioned = _numbers(CITE.sub("", text))
    for gap in disagreements(evidence):
        cited_values = {gap.values[i] for i in ids if i in gap.values}
        if (
            cited_values
            and len(cited_values) < 2
            and any(_numbers(v) & mentioned for v in gap.values.values())
        ):
            return "不同站点给出的数值不一致，请同时引用差异来源并解释口径"
    if not CITE.sub("", text).strip(" .。，\n"):
        return "没有引用对应的正文"
    return ""


def validate_answer(
    text: str, evidence: list[Evidence], *, project: str = ""
) -> list[Evidence] | None:
    if issue(text, evidence, project=project):
        return None
    by_id = {item.id: item for item in evidence}
    return [by_id["S" + i] for i in dict.fromkeys(CITE.findall(text))]
