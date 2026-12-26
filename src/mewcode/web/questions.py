"""没有有效工具调用时，只允许使用公开问句，隔离独立的回答格式要求。"""

from __future__ import annotations

import re

from pydantic import ValidationError

from mewcode.evolution.preferences import private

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


_ANSWER_SUFFIX = re.compile(
    r"[，,。；;？?!！]\s*(?=(?:请)?(?:只(?:需|要)?(?:答|报|说|写|列|输出|回复|回答)"
    r"|分(?:[一二两三四\d])(?:句|点|行)写|(?:未|若未|如果没).{0,18}就只(?:说|回复|答))"
    r"|(?:please )?(?:answer|respond|reply|cite)\b)",
    re.IGNORECASE,
)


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
    topic = "news" if "新闻" in text else "general"
    try:
        if len(text) <= 240 and not re.search(r"[\r\n]", text):
            # 先校验整段，再去掉明确分隔的答复格式，防止截掉敏感标志后误发。
            query = Query(queries=[text], topic=topic)
            question = _ANSWER_SUFFIX.split(text, maxsplit=1)[0]
            return Query(queries=[question], topic=topic) if question != text else query
        parts = text.strip().replace("\r\n", "\n").split("\n")
        question = parts[0].strip()
        if (
            len(parts) > 3
            or len(question) > 512
            or not question.endswith(("?", "？"))
            or _SENSITIVE.search(" ".join(parts))
            or any(not _STYLE.match(p.strip()) for p in parts[1:] if p.strip())
        ):
            return None
        if len(question) <= 240:
            return Query(queries=[question], topic=topic)
        # 英文长问题只选取原文中连续出现的短专名。无法确定主体时要求提供关键词。
        names = {}
        for hit in _PROPER.findall(question):
            name = _QUESTION.sub("", hit)
            if 3 <= len(name) <= 64 and (" " in name or re.search("[A-Z]", name[1:])):
                names.setdefault(name.casefold(), name)
        if names:
            return Query(queries=list(names.values())[:3], topic=topic)
    except ValidationError:
        pass
    return None
