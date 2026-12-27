"""限域检索中，从明确的生平日期定位下一份独立资料。"""

from __future__ import annotations

import re
from datetime import date

from pydantic import ValidationError

from .research import Evidence, Query

_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_SAME_DAY = re.compile(
    r"(?:Which|What) ([a-zA-Z][a-zA-Z -]{2,55}?) was born on the same (?:day|date) as "
    r"([a-zA-Z][a-zA-Z ,.'-]{1,95})\?",
    re.IGNORECASE,
)
_BORN = re.compile(
    r"([^\W\d_][^(\n:;]{1,98}?)\s+\(born "
    r"(?:([A-Z][a-z]+) (\d{1,2}),?|(\d{1,2}) ([A-Z][a-z]+)) (\d{4})\)"
)


def _birth(source: Evidence, comparison: str) -> date | None:
    """只接受开头属于本人且带年月日的生平说明。头衔或中间名不用于构造后续查询。"""
    title = source.title
    match = _BORN.match(source.excerpt)
    if not match or not comparison.endswith(title):
        return None
    parts = title.split()
    full = match[1].split()
    if (
        len(parts) < 2
        or not 2 <= len(full) <= 7
        or parts[0] != full[0]
        or parts[-1] != full[-1]
        or not all(word[0].isupper() for word in full)
        or not re.search(rf"(?<!\w){re.escape(title)}$", comparison)
    ):
        return None
    try:
        month = _MONTHS.index(match[2] or match[5]) + 1
        return date(int(match[6]), month, int(match[3] or match[4]))
    except ValueError:
        return None


_SEASON = re.compile(
    r"(?:Who|What) was the ([a-zA-Z][a-zA-Z -]{1,31}) "
    r"(?:in|during|for) the season (?:that|when|in which) "
    r"([a-zA-Z][a-zA-Z .'-]{2,64}) (?:played|competed|participated) in "
    r"(?:the )?([a-zA-Z][a-zA-Z '-]{2,65})\?",
    re.IGNORECASE,
)
_YEARS = re.compile(r"\b((?:18|19|20)\d{2})[–-](\d{2}|\d{4}) season\b")


def _season_lookup(match, sources: list[Evidence]) -> tuple[list[str], str] | None:
    field, person, league = match.groups()
    seasons = {}
    abbreviation = "".join(w[0] for w in league.split())
    short = league
    for s in sources:
        # 只在同批机构词条正文确认简称时，才使用用户提供的各个词的首字母。
        if (
            s.title == league
            and re.fullmatch("[A-Z]{2,6}", abbreviation)
            and re.search(rf"{re.escape(league)} \({abbreviation}\b", s.excerpt)
        ):
            short = abbreviation
        if s.title != person or not s.excerpt.startswith(person + " "):
            continue
        spans = list(_YEARS.finditer(s.excerpt))
        if len(spans) != 1:
            return None
        span = spans[0]
        start, stop = int(span[1]), span[2]
        if not str(start + 1).endswith(stop):
            return None
        clause = re.split(r"[.!?;]", s.excerpt[: span.start()])[-1]
        if (
            league not in clause
            or not re.search(
                r"\b(?:played|competed|participated)\b", clause, re.IGNORECASE
            )
            or re.search(
                r"\b(?:not|never|without|would|might|if)\b", clause, re.IGNORECASE
            )
        ):
            return None
        seasons.setdefault(f"{start}–{stop}", s.id)
    if len(seasons) != 1:
        return None
    stamp, anchor = next(iter(seasons.items()))
    return [f"{stamp} {league} season", f"{stamp} {short} season {field}"], anchor


def _day_lookup(match, sources: list[Evidence]) -> tuple[list[str], str] | None:
    dates = {}
    for source in sources:
        if when := _birth(source, match[2]):
            dates.setdefault(when, source.id)
    if len(dates) != 1:
        return None
    when, source_id = next(iter(dates.items()))
    key = f"{_MONTHS[when.month - 1]} {when.day}"
    # 来自网页的部分重新格式化为日期。主题只取用户本轮已公开查询的原词。
    terms = [key, f"{key} {when.year} {match[1]}"]
    return terms, source_id


def next_lookup(query: Query, sources: list[Evidence]) -> tuple[Query, str] | None:
    if (
        query.depth != "deep"
        or query.freshness
        or query.domains != ["en.wikipedia.org"]
        or query.topic != "general"
        or len(query.queries) != 1
    ):
        return None
    trusted = [
        s
        for s in sources
        if s.kind == "passage"
        and s.host == "en.wikipedia.org"
        and s.engines == ["wikipedia"]
        and re.fullmatch(r"S[1-9]\d*", s.id)
    ]
    text = query.queries[0]
    if match := _SAME_DAY.fullmatch(text):
        result = _day_lookup(match, trusted)
    elif match := _SEASON.fullmatch(text):
        result = _season_lookup(match, trusted)
    else:
        return None
    if result is None:
        return None
    terms, source_id = result
    try:
        next_query = Query.model_validate({**query.model_dump(), "queries": terms})
    except ValidationError:
        return None
    return next_query, source_id
