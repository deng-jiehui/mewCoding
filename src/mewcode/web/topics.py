"""只从已经校验的查询提取词条名，标题命中仅用于排序和导航。"""

from __future__ import annotations

import re

from .passages import detail_terms, terms

_WORD = r"[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ0-9'’.-]{0,39}"
_TITLE = re.compile(
    rf"(?<![\w-]){_WORD}"
    rf"(?: (?:(?:of the|of|a|the|de|van|von|du|da) )?(?:{_WORD}|\d{{1,4}})){{0,6}}"
    r"(?![\w-])"
)
_QUESTION = re.compile(
    r"^(?:who|where|what|why|which|when|how|did|was|has|is|could|can|please|"
    r"find|search|wikipedia)\b\s*",
    re.IGNORECASE,
)
_UNSAFE = re.compile(r"[\x00-\x1f\x7f@\\/{}<>:|\x60]")
_BOOK = re.compile(r"《([\u4e00-\u9fff][\u4e00-\u9fff0-9·]{1,31})》")
_ORGANIZATION = re.compile(
    r"(?:^|[和与、]|以及)(?:请)?(?:查询|比较|对比|搜索|介绍)?"
    r"([\u4e00-\u9fff]{2,18}?(?:博物馆|博物院|美术馆|大学|图书馆|研究所|科学院|国家公园))"
    r"(?=$|[和与、的？?]|以及|分别|成立|建于|哪|有何|何时|开放|开馆)"
)


def names_in(query: str) -> list[str]:
    """保留专名的介词、编号和拉丁字母变音，不拼接不相邻的词。"""
    if len(query) > 240 or _UNSAFE.search(query):
        return []
    if re.search(r"[\u4e00-\u9fff]", query):
        books = _BOOK.findall(query)
        return list(dict.fromkeys(books or _ORGANIZATION.findall(query)))
    chunks = []
    for match in _TITLE.finditer(query):
        name = _QUESTION.sub("", match[0]).strip(" .'’")
        if name and name.lower() not in {"a", "the", "i", "wikipedia"}:
            chunks.append((name, match.start(), match.end()))
    found = {}
    i = 0
    while i < len(chunks):
        name, _, end = chunks[i]
        if i + 1 < len(chunks):
            other, start, _ = chunks[i + 1]
            if query[end:start] == " and " and (" " not in name or " " not in other):
                joined = name + " and " + other
                if joined in query:
                    name = joined
                    i += 1
        if " " in name and 4 <= len(name) <= 72 and name in query:
            found.setdefault(name.casefold(), name)
        i += 1
    return list(found.values())


def subject_words(text: str) -> set[str]:
    """词条检索不让疑问词单独构成证据，仍允许只含缩写的合法标题。"""
    return detail_terms("", [text]) or terms(text)


def title_mentioned(title: str, query: str) -> bool:
    """识别完整词条名，避免短词误命中长标识符内部。"""
    key = title.casefold().strip()
    if not key or not detail_terms("", [key]):
        return False
    if re.search(r"[\u4e00-\u9fff]", key):
        return key in query.casefold()
    return bool(re.search(r"(?<!\w)" + re.escape(key) + r"(?!\w)", query.casefold()))


def focus_queries(queries, jobs, batches, limit, domains):
    """只补查首次无标题命中的名称，每个子问题优先拿到一次机会。"""
    if limit <= 0:
        return []
    known = {q.casefold() for q in queries}
    choices = []
    for pos, ((engine, index), (batch, warning, _)) in enumerate(
        zip(jobs, batches, strict=True)
    ):
        if engine != "wikipedia" or warning or batch.unavailable:
            continue
        known.update(h.title.casefold() for h in batch.hits if h.excerpt)
        for rank, title in enumerate(names_in(queries[index])):
            host = (
                "zh.wikipedia.org"
                if re.search(r"[\u4e00-\u9fff]", title)
                else "en.wikipedia.org"
            )
            if not domains or host in domains or "wikipedia.org" in domains:
                choices.append((rank, pos, index, title))
    out = []
    for _, pos, index, title in sorted(choices):
        if title.casefold() in known:
            continue
        known.add(title.casefold())
        out.append((pos, index, title))
        if len(out) >= limit:
            break
    return out
