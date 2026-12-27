"""从有限篇幅中定位与子问题有关的正文，保持导语与原始语言。"""

from __future__ import annotations

import html
import re
from collections import Counter


def clean(text: str, limit: int) -> str:
    text = html.unescape(text[:10000])
    text = re.sub(
        r"<[^>]{0,500}>|[\x00-\x1f\u200b-\u200f\u202a-\u202e\ud800-\udfff]", " ", text
    )
    return " ".join(text.split())[:limit]


def terms(value: str) -> set[str]:
    words = set(re.findall(r"[a-z0-9][a-z0-9._+#-]*", value.casefold()))
    # 保留完整的版本号和标识符，同时让 asyncio.TaskGroup 等限定名匹配独立检索词。
    for word in tuple(words):
        if word.isnumeric() or "." not in word:
            continue
        words.update(
            part
            for part in word.strip(".").split(".")
            if len(part) >= 3 and part.isalpha() and part not in {"com", "net", "org"}
        )
    for word in re.findall(r"[\u4e00-\u9fff]+", value):
        words.update(word[i : i + 2] for i in range(max(1, len(word) - 1)))
    return words - {"the", "of", "and", "for", "www", "https", "如何", "查询", "搜索"}


_FILLER = {
    "by",
    "on",
    "to",
    "at",
    "as",
    "is",
    "in",
    "was",
    "be",
    "it",
    "its",
    "an",
    "are",
    "were",
    "why",
    "with",
    "or",
    "from",
    "how",
    "what",
    "who",
    "where",
    "which",
    "when",
    "has",
    "have",
    "did",
    "does",
    "can",
    "this",
    "that",
    "please",
    "tell",
    "什么时候",
    "什么",
    "请问",
    "哪年",
    "介绍",
    "一下",
    "百科",
    "官方",
    "wiki",
    "wikipedia",
}


def detail_terms(title: str, queries: list[str]) -> set[str]:
    """检索词只用于本地选段，排除标题自身及高频提问词。"""
    tokens = terms(" ".join(queries)) - terms(title) - _FILLER
    return {t for t in tokens if len(t) >= 2}


def select_passage(body: str, intro: str, keywords: set[str]) -> str:
    """保留来源上下文，优先选择包含较多稀有检索词的片段。"""
    intro = clean(intro or body, 1400)
    if not body or not keywords:
        return intro
    counts = Counter()
    matches = []
    # 不给外部正文按任意长度分配内存。相邻窗口重叠，减少短语恰好被切断的情况。
    body = body[:240_000]
    seen = set()
    for offset in range(0, len(body), 400):
        piece = clean(body[offset : offset + 610], 610)
        found = terms(piece) & keywords
        if not found:
            continue
        counts.update(found)
        if piece not in intro and piece not in seen:
            seen.add(piece)
            matches.append((offset, piece, found))
    chosen = []
    anchors = []
    covered = set()
    while matches and len(chosen) < 2:

        def score(item):
            return sum(
                (1 if word not in covered else 0.35) / counts[word] ** 0.5
                for word in sorted(item[2])
            )

        location, text, tokens = max(matches, key=score)
        chosen.append(text)
        anchors.append(location)
        covered.update(tokens)
        matches = [m for m in matches if abs(m[0] - location) >= 610]
    if not chosen:
        return intro
    pieces = [intro[:350]]
    for start, fragment in sorted(zip(anchors, chosen)):
        if start == 0:
            pieces[0] = fragment
        else:
            pieces.append(fragment)
    return " … ".join(pieces)[:1600]


def retain_hit(snippet: str, passage: str, keywords: set[str]) -> bool:
    """正文缺失搜索命中的细节时，保留原摘要及其真实来源类型。"""
    return len(terms(snippet) & keywords) > len(terms(passage) & keywords)


def article_targets(sources, queries: list[str], passages: dict[str, str]):
    """按子问题各取一个最匹配的词条，再考虑同一问题里并列的其他实体。"""
    interests: dict[str, set[str]] = {}
    choices = {}
    titles = {
        s.url: terms(s.title)
        for s in sources
        if "wikipedia" in s.engines
        and s.host in {"zh.wikipedia.org", "en.wikipedia.org"}
        and "|" not in s.title
    }
    for index, question in enumerate(queries, 1):
        words = terms(question)
        matches = []
        for source in sources:
            title = titles.get(source.url, set())
            if index not in source.matched or not title:
                continue
            hints = detail_terms(source.title, [question])
            if hints:
                interests.setdefault(source.url, set()).update(hints)
            if title & words:
                matches.append(source)
        exact = [s for s in matches if titles[s.url] <= words]
        if exact:
            # 较短的通用词不能挤掉问题里完整出现的长名称。
            specificity = max(len(titles[s.url]) for s in exact)
            matches = [s for s in exact if len(titles[s.url]) == specificity]
        else:
            matches.sort(
                key=lambda s: len(titles[s.url] & words) / len(titles[s.url] | words),
                reverse=True,
            )
            matches = matches[:1]
        for source in matches:
            hints = detail_terms(source.title, [question])
            if source.title.casefold() == question.casefold():
                # 精确标题命中可以用同题中更详细的检索词选段。仍按实际命中记录子问题。
                related = [
                    q
                    for q in queries
                    if q.casefold().startswith(question.casefold() + " ")
                ]
                hints.update(detail_terms(source.title, related))
                if hints:
                    interests.setdefault(source.url, set()).update(hints)
            if hints - terms(clean(passages.get(source.url, ""), 1600)):
                choices.setdefault(source.url, set()).add(index)
    remaining = [s for s in sources if s.url in choices]
    selected = []
    covered = set()
    while remaining and len(selected) < 2:
        source = max(remaining, key=lambda s: len(choices[s.url] - covered))
        remaining.remove(source)
        selected.append(source)
        covered.update(choices[source.url])
    return interests, selected
