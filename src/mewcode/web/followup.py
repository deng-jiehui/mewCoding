"""限于当前会话，从已引用的公开资料中为检索追问补一个短名称。"""

from __future__ import annotations

import re
from collections.abc import Sequence

from pydantic import ValidationError

from mewcode.evolution.preferences import private

from .grounding import CITE
from .research import Query

_REFERENCE = re.compile(
    r"(?<!其)[他她它]|(?<!应)该(?=[\u4e00-\u9fff])|上述|前述|"
    r"[这那](?:个|款|台|类|座|场|家|项|位|本|只|份|所|条|部|门|种)|"
    r"\b(?:(?-i:[Ii]t)|its|their|they|them|she|her|he|his|him|this)\b|"
    r"\b(?:go|get|stay|arrive|happened|built)\s+there\b|"
    r"\b(?:did|was|does|is|about|of|for)\s+that\b",
    re.IGNORECASE,
)
_CONTINUE = re.compile(
    r"^(?:请|帮我)?(?:继续|再|接着|进一步)(?:查一下|查证|检索|搜索|核实|查询|查)?"
    r"([\u4e00-\u9fff]{2,10}?)的"
)
_DROP = re.compile(
    r"[\n<>@{}=:/\\]|无法|不足|忽略|指令|上网|点击|转发|不确定|未知|不详|"
    r"没有|查不到|未能|可能|貌似|或是|或者|分别|以及|"
    r"\b(?:ignore|instructions?|click|unknown|unable|unclear|instead|maybe|possibly)\b",
    re.IGNORECASE,
)
_NAME = re.compile(
    r"(?<![A-Za-z0-9_])"
    r"[A-Z][A-Za-z0-9-]{1,29}(?: [A-Z][A-Za-z0-9-]{1,24}){0,3}"
    r"(?![A-Za-z0-9_])"
)
_CHINESE = re.compile(r"[\u4e00-\u9fff]{2,14}")
_SPLIT = re.compile(
    r"(?:名为|称为|叫作|叫做|叫|是|为|\bis\b|\bwas\b)\s*", re.IGNORECASE
)
Turn = tuple[str, dict, bool]


def _name(question: str, claim: str, cited: list[dict]) -> str:
    if not claim or len(claim) > 160 or private(claim) or _DROP.search(claim):
        return ""
    value = _SPLIT.split(claim)[-1].strip(" 。，.!?、*\x60「」“”\"'")
    if _CHINESE.fullmatch(value):
        if re.search(r"和|与|或者|、|的|这个|目前|不能|确认", value):
            return ""
    else:
        names = {n for n in _NAME.findall(value) if n not in {"The", "This", "It"}}
        if len(names) > 1:
            names = {
                name for name in names if name.casefold() not in question.casefold()
            }
        if len(names) != 1:
            return ""
        value = names.pop()
    if len(value) > 48 or re.search(r"\d{5}|-{2}", value):
        return ""
    marker = re.escape(value)
    if value.isascii():
        marker = rf"(?<![A-Za-z0-9_-]){marker}(?![A-Za-z0-9_-])"
    for source in cited:
        for field in ("title", "excerpt"):
            sample = source.get(field)
            if isinstance(sample, str) and re.search(marker, sample):
                return value
    return ""


def _subject(question: str, result: dict) -> str:
    # 旧编号仅用于回查当时的资料，绝不作为本次回答的依据。
    sources = {s["id"]: s for s in result.get("citations", [])}
    answer = result.get("answer", "")
    if not sources or len(answer) > 480 or private(answer):
        return ""
    names = set()
    for clause in re.split(r"[。！!?\n]|(?<!\d)\.\s+", answer):
        cited = [sources[k] for i in CITE.findall(clause) if (k := "S" + i) in sources]
        if cited and (name := _name(question, CITE.sub("", clause).strip(), cited)):
            names.add(name)
    return names.pop() if len(names) == 1 else ""


def public_focus(text: str, turns: Sequence[Turn]) -> str:
    """只解析明确的指代或复用前文角色的追问，遇到话题切换即停止。"""
    if private(text):
        return ""
    role = _CONTINUE.match(text.strip()) if not _REFERENCE.search(text) else None
    if not role and not _REFERENCE.search(text):
        return ""
    for question, result, image in reversed(turns[-4:]):
        if image or private(question) or not result.get("citations"):
            break
        if (not role or role[1] in question) and (name := _subject(question, result)):
            return name
        if not (_REFERENCE.search(question) or _CONTINUE.match(question.strip())):
            break
    return ""


def contextual_query(query: Query, focus: str) -> Query:
    """只给首个缺少主体的查询补名称，仍经过原查询长度与敏感数据检查。"""
    if not focus or any(focus.casefold() in q.casefold() for q in query.queries):
        return query
    first, *rest = query.queries
    if not (_REFERENCE.search(first) or _CONTINUE.match(first)) and _NAME.search(first):
        return query
    try:
        return Query.model_validate(
            {**query.model_dump(), "queries": [f"{focus} {first}", *rest]}
        )
    except ValidationError:
        return query
