"""没有有效工具调用时，只允许使用公开问句，隔离独立的回答格式要求。"""

from __future__ import annotations

import re

from pydantic import ValidationError

from mewcode.evolution.preferences import private

from .events import EVENT_PHRASES
from .research import _SENSITIVE, Query

_STYLE = re.compile(
    r"^(?:(?:please\s+)?(?:answer|respond|reply|cite|include|give|return|use|"
    r"provide|write)\b|(?:请|只需|只要|仅需|只用|仅用|用|按|仅|只)"
    r".{0,15}(?:回答|答复|回复|注明|列出|引用|附上|输出|来源|简短|一行))",
    re.IGNORECASE,
)
_RESTRICTED = re.compile(
    r"[@{}<>\\\x60]|~~~|://|(?:\b(?:my|mine|our|me|private|confidential|internal|"
    r"account|e-?mail|phone|password)\b)|"
    r"我的|我们|内部|私人|个人|机密|手机号|住址|家庭地址|邮箱|证件",
    re.IGNORECASE,
)
_PROPER = re.compile(
    r"(?<![A-Za-z0-9])"
    r"[A-Z][A-Za-z0-9-]{1,35}"
    r"(?: (?:of |the |and |de |van )?[A-Z][A-Za-z0-9-]{1,35}){0,4}"
)
_QUESTION = re.compile(
    r"^(?:who|what|why|where|which|when|how|did|was|does|the|in|if|is|can|has)\b\s*",
    re.IGNORECASE,
)


_CONVERSION = re.compile(
    r"(?<=[?？])\s*(?:(?:please\s+)?convert\s+"
    r"(?:(?:this|the)\s+(?:number|answer|result|value|distance|time)|it|this)"
    r"\s+(?:to|into)\s+[a-z]{1,24}(?: [a-z]{1,24}){0,2}"
    r"|(?:请)?(?:将(?:该值|结果|答案|数值))?(?:换算|转换)(?:为|成)"
    r"[\u4e00-\u9fffA-Za-z]{1,12})[。.!！]?\s*$",
    re.IGNORECASE,
)
_ANSWER_SUFFIX = re.compile(
    r"[，,。；;？?!！]\s*(?=(?:请)?(?:只(?:需|要)?(?:答|报|说|写|列|输出|回复|回答)"
    r"|分(?:[一二两三四\d])(?:句|点|行)写|(?:未|若未|如果没).{0,18}就只(?:说|回复|答))"
    r"|(?:please )?(?:answer|respond|reply|cite)\b)",
    re.IGNORECASE,
)


_NEWS = re.compile(
    r"新[闻聞](?!学|學|系|稿写作|稿寫作)|\bnews\b(?!\s+(?:feed|site|app|api|outlet|channel)s?\b)",
    re.IGNORECASE,
)
_NEWS_TIME = {
    "day": r"今日|今天|(?:最近|过去|過去|近)(?:一天|24小时|24小時)|\btoday\b|(?:last|past) 24 hours",
    "week": r"(?:最近|过去|過去|近)(?:一周|1周|一週|1週|七天|7天)|\b(?:(?:last|past) (?:7|seven) days|past week)\b",
    "month": r"(?:最近|过去|過去|近)(?:一个月|一個月|30天)|\b(?:(?:last|past) 30 days|past month)\b",
    "year": r"(?:最近|过去|過去|近)(?:一年|12个月|12個月)|\b(?:(?:last|past) 12 months|past year)\b",
}


def news_scope(text: str) -> dict[str, str]:
    """提取明确的新闻窗口，历史月份和多个条件不自动合并。"""
    if len(text) > 1024 or not _NEWS.search(text):
        return {}
    ranges = [
        name
        for name, pattern in _NEWS_TIME.items()
        if re.search(pattern, text, re.IGNORECASE)
    ]
    scope = {"topic": "news"}
    if len(ranges) == 1:
        scope["freshness"] = ranges[0]
    return scope


def public_question(text: str) -> Query | None:
    """原样外发前排除私人内容、代码和回答指令，长问句只取公开专名。"""
    if (
        not text.strip()
        or len(text) > 1024
        or re.search(r"https?://", text, re.IGNORECASE)
    ):
        return None
    if private(text) or _RESTRICTED.search(text):
        return None
    scope = news_scope(text)
    try:
        if len(text) <= 240 and not re.search(r"[\r\n]", text):
            # 先校验整段，再去掉明确分隔的答复格式，防止截掉敏感标志后误发。
            query = Query(queries=[text], **scope)
            question = _ANSWER_SUFFIX.split(_CONVERSION.sub("", text), maxsplit=1)[0]
            return Query(queries=[question], **scope) if question != text else query
        parts = text.strip().replace("\r\n", "\n").split("\n")
        question = parts[0].strip()
        if (
            len(parts) > 3
            or len(question) > 512
            or _SENSITIVE.search(" ".join(parts))
            or any(not _STYLE.match(p.strip()) for p in parts[1:] if p.strip())
        ):
            return None
        # 只丢弃紧随问号的简短换算要求，完整原文已通过敏感内容检查。
        question = _CONVERSION.sub("", question)
        if not question.endswith(("?", "？")):
            return None
        if len(question) <= 240:
            return Query(queries=[question], **scope)
        # 英文长问题只选取原文中连续出现的短专名。无法确定主体时要求提供关键词。
        names = {}
        for hit in _PROPER.findall(question):
            name = _QUESTION.sub("", hit)
            if 3 <= len(name) <= 64 and (" " in name or re.search("[A-Z]", name[1:])):
                names.setdefault(name.casefold(), name)
        if names:
            return Query(queries=list(names.values())[:3], **scope)
    except ValidationError:
        pass
    return None


def comparison_query(query: Query) -> Query:
    """仅拆分当前已校验问题中明确并列的两个主题，不使用旧消息或网页原文。"""
    if (
        query.topic != "general"
        or query.freshness
        or query.depth != "deep"
        or len(query.domains) != 2
        or len(query.queries) != 1
    ):
        return query
    text = query.queries[0]
    if _RESTRICTED.search(text) or re.search(r"\bsite:|[|()]", text, re.IGNORECASE):
        return query
    english = re.match(
        r"^(compare|order|sort|contrast|arrange|for)\s+(?:the\s+)?(.+)$",
        text,
        re.IGNORECASE,
    )
    chinese = re.match(r"^(?:请)?(比较|对比|把|将)(.+)", text)
    shared = False
    if english:
        if english[1].lower() == "for" and not re.search(
            r"\b(?:timeline|compare|order|chronological)\b", text, re.IGNORECASE
        ):
            return query
        subject = re.split(
            r"[,;?!]|\.(?:\s|$)|\s+(?:from (?:earliest|latest)|by (?:year|date)|"
            r"in (?:order|chronological))\b",
            english[2],
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0]
        parts = re.split(r"\s+(?:and|versus|vs\.?)\s+", subject, flags=re.IGNORECASE)
        if len(parts) != 2 or not all(
            re.fullmatch(r"[A-Za-z][\w .'+-]{2,64}", p) for p in parts
        ):
            return query
        left, right = (p.split() for p in parts)
        if len(left) == 1 and len(right) == 2 and right[-1].islower():
            # 并列的单词共用名词时保留原始组合，避免两个分支丢失共同限定。
            parts[0] += " " + right[-1]
            shared = True
        elif len(left) < 2 or len(right) < 2:
            return query
    elif chinese:
        if chinese[1] in {"把", "将"} and not re.search(
            r"排序|排列|顺序|早到晚|晚到早|先后|分别|对比|比较", text
        ):
            return query
        subject = re.split(
            r"[，。；：？！]|这两(?:件事|个|项|者)|按(?:先后|时间|从早|从晚|年代)",
            chinese[2],
            maxsplit=1,
        )[0]
        parts = re.split(r"以及|和|与|、", subject)
        if len(parts) != 2 or not all(
            re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9]{4,36}", p) for p in parts
        ):
            return query
    else:
        return query
    if parts[0].casefold() == parts[1].casefold():
        return query
    try:
        return Query.model_validate(
            {**query.model_dump(), "queries": parts + ([subject] if shared else [])}
        )
    except ValidationError:
        return query


_EVENT_QUESTION = re.compile(
    r"(?:according to [\w .'-]{2,50},\s*)?"
    r"(?:(?:in )?(?:what|which) year|when|on (?:what|which) date) did "
    r"(?:the )?([A-Za-z][a-z0-9 .'-]{1,72}?) ([a-z]+)\?",
    re.IGNORECASE,
)


def date_queries(query: Query, text: str) -> Query:
    """只处理用户限定范围内的当前问题，不引用历史、网页或猜测的日期。"""
    if (
        query.depth != "deep"
        or query.freshness
        or query.topic != "general"
        or not query.domains
        or len(text) > 512
        or _SENSITIVE.search(text)
        or _RESTRICTED.search(text)
        or private(text)
    ):
        return query
    current = query.queries
    variants = []
    if len(current) == 1 and current[0] == text.strip():
        match = _EVENT_QUESTION.fullmatch(current[0])
        if not match or re.search(r"\b(?:and|or|not|never)\b", match[1], re.IGNORECASE):
            return query
        event = EVENT_PHRASES.get(match[2].lower())
        if event:
            variants = [current[0], f"{match[1]} {event[1]}"]
    elif len(current) == 3 and len(query.domains) == 2 and current[2] in text:
        # 共享名词必须是同一句中明确要求核对日期的事件，保留用户并列短语。
        left, right, combined = current
        a, b = left.split(), right.split()
        if len(a) != 2 or len(b) != 2 or a[1] != b[1]:
            return query
        for noun, phrase in EVENT_PHRASES.values():
            if a[1] not in {noun + "s", noun + "es"}:
                continue
            if re.search(rf"\b{noun} (?:date|year)s?\b", text, re.IGNORECASE):
                variants = [f"{a[0]} {phrase}", f"{b[0]} {phrase}", combined]
                break
    if not variants:
        return query
    try:
        return Query.model_validate({**query.model_dump(), "queries": variants})
    except ValidationError:
        return query


def linked_question(query: Query) -> bool:
    """问题明确要求从已知实体推出另一个对象或时间时，首批材料可能只够回答前半步。"""
    if query.freshness or len(query.queries) != 1:
        return False
    text = query.queries[0]
    return bool(
        re.search(
            r"\b(?:same (?:day|date|year|season|time|period|city|country) as"
            r"|(?:years?|months?|days?) (?:before|after)"
            r"|(?:year|season|period) (?:that|when|in which))\b"
            r"|同一(?:年|月|天|届|时期|赛季)|[年天]之?[前后].{0,18}(?:谁|哪|何)",
            text,
            re.IGNORECASE,
        )
    )
