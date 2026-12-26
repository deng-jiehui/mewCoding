"""基于本轮证据核对可机械验证的引用、实体和数值。无法替代语义事实审查。"""

from __future__ import annotations

import re

from .research import Evidence, disagreements

CITE = re.compile(r"\[S(\d+)\]", re.IGNORECASE)
_AFTER = re.compile(
    r"([。！？!?]|\.(?=\s|\[))[ \t]*((?:\[S\d+\][ \t]*)+)", re.IGNORECASE
)
_DATE = re.compile(r"(?<!\d)(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})(?:日)?(?!\d)")
_NUMBER = re.compile(
    r"(?<!\d)(?:\d+(?:\.\d+)*%|\d+(?:\.\d+){2,}|(?:1\d|20)\d\d|"
    r"\d+(?:\.\d+)?(?:万|亿|千|百|元|人|家|美元|公里|平方|摄氏度|°C|倍|条|个|次))"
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


def _numbers(value: str) -> set[str]:
    value = re.sub(r"(?<=\d),(?=\d{3}\b)", "", value)
    value = re.sub(r"\s+", "", value).replace("％", "%")
    dates = {f"{y}-{int(m)}-{int(d)}" for y, m, d in _DATE.findall(value)}
    return dates | set(_NUMBER.findall(value))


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


def issue(text: str, evidence: list[Evidence]) -> str:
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
    for clause in re.split(r"[。！？!?\n]|(?<!\d)\.\s+", normalized):
        claim = CITE.sub("", clause).strip()
        samples = [by_id["S" + i] for i in CITE.findall(clause)]
        if not claim:
            continue
        if not samples:
            if (
                _numbers(claim)
                or _entities(claim)
                or (
                    len(claim) >= 16
                    and not claim.endswith(("：", ":"))
                    and not claim.startswith("#")
                )
            ):
                return "有独立事实没有在同一句标注来源"
            continue
        source = " ".join(f"{s.title} {s.excerpt}" for s in samples)
        if _entities(claim) - {w.casefold() for w in _WORD.findall(source)}:
            return "所引资料中没有对应的实体或技术名称"
        date_stamps = " ".join(s.published or "" for s in samples)
        if _numbers(claim) - _numbers(source + " " + date_stamps):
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


def validate_answer(text: str, evidence: list[Evidence]) -> list[Evidence] | None:
    if issue(text, evidence):
        return None
    by_id = {item.id: item for item in evidence}
    return [by_id["S" + i] for i in dict.fromkeys(CITE.findall(text))]
