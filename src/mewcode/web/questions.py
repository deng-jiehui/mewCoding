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


def public_question(text: str) -> Query | None:
    """保留短查询的原有校验，不把换行后的指示、代码或整段长输入发给搜索服务。"""
    if (
        not text.strip()
        or len(text) > 1024
        or re.search(r"https?://", text, re.IGNORECASE)
    ):
        return None
    if private(text):
        return None
    topic = "news" if "新闻" in text else "general"
    try:
        if len(text) <= 240 and not re.search(r"[\r\n]", text):
            return Query(queries=[text], topic=topic)
        parts = text.strip().replace("\r\n", "\n").split("\n")
        question = parts[0].strip()
        if (
            len(parts) > 3
            or len(question) > 512
            or not question.endswith(("?", "？"))
            or _SENSITIVE.search(" ".join(parts))
            or _RESTRICTED.search(text)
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
