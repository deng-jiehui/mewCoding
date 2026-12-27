"""历史事件检索只用明确的已发生表述辅助排序，年份仍由引用检查核验。"""

import re

INDEX_DATE = re.compile(
    r"^\s*(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+"
    r"\d{1,2},?\s+\d{4}|\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?)\s*[·|]\s*",
    re.IGNORECASE,
)


# 年份问题仅保留原有实体，补充常见的已发生事件表述，避免只搜到活动预告。
EVENT_PHRASES = {
    "open": ("opening", "opened on"),
    "close": ("closure", "closed on"),
    "begin": ("start", "began on"),
    "end": ("end", "ended on"),
    "launch": ("launch", "was launched"),
    "start": ("start", "started on"),
    "arrive": ("arrival", "arrived on"),
    "depart": ("departure", "departed on"),
    "debut": ("debut", "debuted on"),
    "premiere": ("premiere", "premiered on"),
}


def event_terms(query: str) -> tuple[str, str] | None:
    for _, phrase in EVENT_PHRASES.values():
        if query.lower().endswith(" " + phrase):
            subject = query[: -len(phrase) - 1].strip()
            if re.fullmatch(r"[A-Za-z][A-Za-z0-9 .'-]{1,72}", subject):
                return subject, phrase.split()[-1 if phrase.startswith("was ") else 0]
    return None


def dated_excerpt(event: tuple[str, str], title: str, excerpt: str) -> bool:
    """页面发布日期与活动预告不作为完成时间。主体须在摘录或标题中出现。"""
    subject, verb = event
    text = INDEX_DATE.sub("", excerpt[:750])
    name = rf"\b{re.escape(subject)}\b"
    for match in re.finditer(rf"\b{verb}\b", text, re.IGNORECASE):
        start, end = match.span()
        before = re.split(r"[.!?;。！？]", text[max(0, start - 84) : start])[-1]
        after = re.split(r"[.!?;。！？]", text[end : end + 72], maxsplit=1)[0]
        if re.search(
            r"\b(?:scheduled|will|planned|expected|to be|not)\b", before, re.IGNORECASE
        ):
            continue
        if not re.search(r"\b(?:1\d{3}|20\d\d)\b", before[-36:] + " " + after):
            continue
        if re.search(name, before + " " + after, re.IGNORECASE):
            return True
        if (not before.strip() or before.strip().endswith(":")) and re.search(
            name, title, re.IGNORECASE
        ):
            return True
    return False
