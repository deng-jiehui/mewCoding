"""为纯文本问答标记候选来源。只回传服务端编号，词面匹配不代表可信。"""

import re

from .events import INDEX_DATE
from .passages import terms
from .research import Evidence
from .topics import subject_words

_MULTIPLE = re.compile(
    r"\b(?:or|and|compare|between|list|each|timeline|breakdown|explain|why)\b"
    r"|对比|分别|列举|比较|以及|何种区别|为什么|解释|原因|哪些",
    re.IGNORECASE,
)
_NUMBER = re.compile(
    r"\b(?:how (?:many|much|long|large|far|high|old)|which .{0,48}version|"
    r"what .{0,48}version|what year|what time)\b"
    r"|多少|几点|多大|多长|哪年|哪一年|哪个版本|什么版本",
    re.IGNORECASE,
)


def source_hint(question: str, sources: list[Evidence]) -> str:
    """只提示单项数值题，站名也必须在问题中逐词出现。"""
    if (
        len(question) > 300
        or len(re.findall(r"[?？]", question)) != 1
        or not question.strip().endswith(("?", "？"))
        or _MULTIPLE.search(question)
        or not _NUMBER.search(question)
    ):
        return ""
    names = {
        word.lower()
        for word in re.findall(
            r"(?<![a-zA-Z0-9_-])[A-Z][a-zA-Z0-9-]{2,40}(?![a-zA-Z0-9_-])", question
        )
    } - {"what", "how", "which", "according", "when", "where", "the"}
    if not names:
        return ""
    words = subject_words(question) - {"according", "how", "many", "much"}
    candidates = []
    for s in sources:
        labels = s.host.lower().split(".")
        if (
            len(labels) < 2
            or labels[-2] not in names
            or not re.fullmatch(r"S[1-9]\d*", s.id)
        ):
            continue
        text = INDEX_DATE.sub("", s.excerpt)
        overlap = len((words - {labels[-2]}) & terms(text))
        if overlap and re.search(r"\d", text):
            candidates.append((s.kind == "passage", overlap, f"[{s.id}]"))
    if not candidates:
        return ""
    # 词形差异可能只少匹配一词，同时提示这类材料，仍须核实权威性与问题条件。
    best = max(item[:2] for item in candidates)
    ids = "、".join(
        ref
        for body, score, ref in candidates
        if body == best[0] and score >= best[1] - 1
    )
    return (
        f"请优先核实域名和内容匹配的候选{ids}。词面相似不代表可信。"
        "核对机构、对象、单位和原文，确有直接依据时只答所问的数值和同句引用。"
        "不要补写其他来源的近似数字。确有冲突或依据不足请说明。"
    )
