"""从用户原话提取有限的展示与工作习惯。没有自由文本记忆或授权字段。"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Literal

from pydantic import BaseModel, Field

from mewcode.delegation import SOLO_PATTERN

_PATTERNS = {
    "language": {"中文": r"中文|汉语|chinese\b", "英文": r"英文|英语|english\b"},
    "length": {
        "简洁": r"简洁|简短|精简|简明|太啰嗦|太长了|少废话|concise|briefly|shorter",
        "详细": r"详细|展开讲|太简略|细致|in detail|more detail|longer answers",
    },
    "format": {
        "表格": r"表格|表格形式|as a table|tables\b",
        "分点": r"分点|分条|列表形式|bullet points",
        "段落": r"段落形式|用段落|in paragraphs",
    },
    "order": {
        "结论先行": r"先给结论|结论先行|先说结论|answer first",
        "先分析原因": r"先分析原因|先说原因|先分析再|root cause first",
    },
    "tests": {"pytest": r"\bpytest\b", "unittest": r"\bunittest\b"},
    "packages": {"pnpm": r"\bpnpm\b", "npm": r"\bnpm\b", "uv": r"\buv\b"},
    "convention": {"PEP 8": r"\bpep\s*8\b|pep8"},
    "comments": {
        "中文注释": r"注释(?:请|使用|用|写成|都|采用|为|写)?(?:用)?中文|中文注释|comments in chinese",
        "英文注释": r"注释(?:请|使用|用|写成|都|采用|为|写)?(?:用)?英文|英文注释|comments in english",
    },
    "location": {"标出文件和行号": r"标.{0,6}行号|文件和行号|file and line"},
    "review": {
        "按严重程度排序": r"按严重(?:性|程度)|按优先级排序|order by severity",
    },
    "delegation": {
        "单独执行": SOLO_PATTERN,
        "按需协同": r"恢复自动分工|自动决定是否并行|按需协同|resume auto delegation",
    },
    "sources": {"给出来源链接": r"附.{0,5}链接|给出来源|引用来源|include sources"},
}
_DURABLE = re.compile(
    r"以后|今后|默认|我(?:更)?(?:喜欢|偏好|习惯)|每次|一直|记住|始终|总是|"
    r"\b(always|remember|i prefer|by default|from now on)\b",
    re.IGNORECASE,
)
_CORRECTION = re.compile(
    r"太啰嗦|太长了|太简略|再.{0,3}一点|改为|能否更|下次|请更|"
    r"too verbose|more detail|shorter please|"
    r"(?:请|回答|回复|审查|输出|展示).{0,8}(?:表格|分点|简洁|详细|中文|英文)|"
    r"(?:中文|英文|表格|简洁|详细)(?:展示|回复|回答|输出)",
    re.IGNORECASE,
)
_SKIP = re.compile(
    r"仅这次|本次|这一轮|这次|临时|这回|只限|just this|this time|for now",
    re.IGNORECASE,
)
_PRIVATE = re.compile(
    r"不要记|别记|不用记|不保存|无痕|临时对话|do not remember|don't remember|incognito",
    re.IGNORECASE,
)
_SECRET = re.compile(
    r"api[_ -]?key|password|secret|authorization|bearer\s+|sk-[A-Za-z\d_-]{8,}|"
    r"密钥|密码|令牌|access[_ -]?token|-----BEGIN|https?://\S+\?\S+=",
    re.IGNORECASE,
)
_QUOTED = re.compile(
    r"[<>「」『』“”{}\"]|```|'[^']+'|用户说|原文是|引述|转述|https?://|翻译|"
    r"总结.{0,8}(网页|文档|文字)|日志|示例|"
    r"translate|summari[sz]e|\breturn\b|ignore previous",
    re.IGNORECASE,
)
_PRODUCT = re.compile(
    r"(?:实现|修复|开发|处理|设计|新增|支持|排查|测试|implement|fix|design).{0,120}"
    r"(?:默认|每次|总是|always|by default)|"
    r"(?:默认|每次|always).{0,40}(?:界面|页面|网站|网页|按钮|bug|异常|报错)",
    re.IGNORECASE,
)
_PROJECT = re.compile(
    r"本项目|这个项目|项目里|该项目|本仓库|当前仓库|this repo|this project",
    re.IGNORECASE,
)
_LOCAL_PREFIX = rf"(?:(?:只|仅)?在?(?:{_PROJECT.pattern})(?:里|中|内)?)"
_SENTENCE = re.compile(r"[。！？\n;；]|(?<=[.!?])\s+")
_CLAUSE = re.compile(r"[，,]|(?=改用)")
_GLOBAL = re.compile(
    r"全局|所有项目|所有仓库|跨项目|globally|all projects|every project", re.IGNORECASE
)
_WORK = re.compile(
    r"^\s*(?:(?:请你?|帮我|同时|再|顺便|然后|接着|现在|接下来|并且?|本项目|本仓库)\s*){0,5}"
    r"(?:修复|修改|实现|增加|新增|开发|更新|设计|排查|重构|处理|优化|删除|生成|改造|导出)"
    r"|^\s*(?:please\s+)?(?:fix|implement|build|change|update|design|add|remove|refactor)\b",
    re.IGNORECASE,
)


_ADDRESS = re.compile(
    r"回答|汇报|回复|答复|我(?:更)?(?:喜欢|偏好|习惯)|记住|"
    r"\b(?:answer|reply|respond|i prefer|remember)\b",
    re.IGNORECASE,
)


def _style_clauses(sentence: str) -> Iterator[str | None]:
    """None 表示新工作项，直到用户再次指定助手行为，忽略其产品要求。"""
    working = False
    for clause in _CLAUSE.split(sentence):
        if _PRODUCT.search(clause) or _WORK.search(clause):
            working = True
            yield None
        elif not working or _ADDRESS.search(clause):
            working = False
            yield clause


# 不把自由文本写入提示。格式只控制助手汇报，不能更改代码和下游接口。
_PRESENTATION = {
    "表格": (
        "最终答复请用 Markdown 表格汇报。按本次任务选择表头，"
        "下一行写列分隔符（如 | --- | --- |），再逐行填写实际结果。"
    ),
    "分点": "最终答复请分点汇报，每项以「- 」开头，每点只写一件事。",
    "段落": "最终答复请用连贯的自然段汇报，每段集中说明一个主题。",
}
_EXACT_REPLY = re.compile(
    r"(?:只|仅|只能|仅需|务必只)\s*(?:返回|输出|回复|回答|提供|给出|给我|展示)|"
    r"直接给出(?:代码|命令|补丁|文件|路径|结果)|不要解释|不用解释|"
    r"(?:用|以)\s*(?:json|ya?ml|csv|xml|diff|toml)\s*(?:格式)?(?:回答|回复|输出|返回)|"
    r"\b(?:only\s+(?:output|return|say|reply|respond|provide|give)|"
    r"(?:reply|return|answer|respond|output|give|provide)\s+(?:with\s+|in\s+)?"
    r"(?:(?:valid|raw|plain|strict)\s+)?(?:only|json|ya?ml|csv|xml|toml|diff)|"
    r"no explanation)\b",
    re.IGNORECASE,
)


_FORGET = {
    "delegation": "协同|分工|并行|委派|多智能体",
    "language": "语言",
    "convention": "规范",
    "comments": "注释",
    "location": "行号",
    "length": "长度|详略",
    "format": "格式",
    "order": "顺序",
    "tests": "测试",
    "packages": "包管理",
    "review": "严重程度|严重性|审查排序|审查偏好",
    "sources": "引用|来源",
}


def private(text: str) -> bool:
    return bool(_PRIVATE.search(text) or _SECRET.search(text))


def scenario(text: str) -> str:
    for scope, pattern in [
        ("review", r"代码审查|审查代码|评审|code.review|review\b"),
        ("search", r"联网|搜索|查资料|web search"),
        ("vision", r"看图|识图|识别图片|分析图片|image analysis"),
        ("test", r"写测试|单元测试|回归测试|unit tests?"),
    ]:
        if re.search(pattern, text, re.IGNORECASE):
            return scope
    return "general"


def _matches(text: str) -> dict[str, str]:
    result = {}
    for key, choices in _PATTERNS.items():
        source = text
        if key == "language":
            for comment in _PATTERNS["comments"].values():
                source = re.sub(comment, "", source, flags=re.IGNORECASE)
        found = [
            v
            for v, pat in choices.items()
            if re.search(pat, source, re.IGNORECASE | re.ASCII)
        ]
        if len(found) == 1:
            result[key] = found[0]
    return result


_REPORT_REQUEST = re.compile(
    r"^\s*(?:(?:本项目|本仓库|下次起|以后|今后|最后|这次|本次|本轮|默认|请你?|最终)\s*){0,4}"
    r"(?:改用|用|以|使用|采用)\s*(?:markdown\s*)?"
    r"(?:表格|分点|分条|列表|段落)(?:形式|方式)?\s*(?:汇报|回答|回复|答复)"
    r"|^\s*(?:please\s+)?(?:reply|respond|answer|report)\s+(?:in|with|as)\s+"
    r"(?:bullet points|paragraphs|a table)\b",
    re.IGNORECASE,
)


def requested_report(text: str) -> str:
    """只用当轮给助手的明确汇报要求约束已学流程，不保存、拼接或复述用户原文。"""
    if (
        private(text)
        or len(text) > 500
        or _QUOTED.search(text)
        or _EXACT_REPLY.search(text)
        or re.search(
            r"[?？]|忘记|忘掉|不要|不用|禁止|清除|别用|\b(?:not|never)\b",
            text,
            re.IGNORECASE,
        )
    ):
        return ""
    formats = set()
    for sentence in _SENTENCE.split(text):
        for clause in _style_clauses(sentence):
            if clause and _REPORT_REQUEST.search(clause):
                formats.add(_matches(clause).get("format"))
    if len(formats) != 1:
        return ""
    return _PRESENTATION.get(formats.pop(), "")


def preference_choices() -> dict[str, list[str]]:
    """前端只展示可枚举的表达习惯，不暴露本地委派策略。"""
    return {k: list(items) for k, items in _PATTERNS.items() if k != "delegation"}


_Reset = tuple[bool, str, set[str]]
_EN_FIELDS = {
    "language": "language",
    "length": "length",
    "verbosity": "length",
    "format": "format",
    "formatting": "format",
    "order": "order",
    "comments": "comments",
    "delegation": "delegation",
    "citations": "sources",
    "sources": "sources",
    "testing": "tests",
    "package manager": "packages",
}


def _reset_clause(clause: str) -> _Reset | None:
    """明确的分句才可撤回，英文指令用完整匹配，避免删掉不认识的设置。"""
    if re.match(r"^(?:please )?forget my\b", clause, re.IGNORECASE):
        match = re.fullmatch(
            r"(?:please )?forget my (?:(code review|web search|image analysis|unit tests?) )?"
            r"(?:([a-z ]{1,24}) )?(preferences?)(?: for (this project|this repo))?\.?",
            clause.casefold(),
        )
        if not match:
            return None
        context, key, noun, project = match.groups()
        if not key and noun == "preference":
            return None
        if key and key not in _EN_FIELDS:
            return None
        return (
            bool(project),
            scenario(context or ""),
            {_EN_FIELDS[key]} if key else set(),
        )
    if not re.match(
        rf"^(?:{_LOCAL_PREFIX}\s*)?(?:请你?|麻烦你?)?(?:帮我)?(?:忘记|忘掉|清除)",
        clause,
        re.IGNORECASE,
    ):
        return None
    if re.search(r"怎么|如何|为什么|[?？]|功能|按钮|页面|接口|实现", clause):
        return None
    targets = {key for key, pat in _FORGET.items() if re.search(pat, clause)}
    if not re.search(r"偏好|习惯|要求", clause) and not any(
        re.search(f"(?:{_FORGET[key]})$", clause) for key in targets
    ):
        return None
    if re.search(r"偏好(?:时|后|会|是否|的|之前|之后)", clause):
        return None
    if not targets and not re.search(r"所有偏好|全部偏好|清除偏好", clause):
        return None
    return bool(_PROJECT.search(clause)), scenario(clause), targets


def _changes(text: str) -> list[str | _Reset]:
    if private(text) or len(text) > 500 or _QUOTED.search(text):
        return []
    if not re.search(r"忘记|忘掉|清除|forget", text, re.IGNORECASE):
        return [text]
    # 仅合并紧邻撤回的项目限定，不改变其他偏好分句的作用域。
    merged = re.sub(
        rf"(^|[。！，,;\n；？?])\s*({_LOCAL_PREFIX})\s*[，,]\s*"
        r"(?=(?:请你?|麻烦你?)?(?:帮我)?(?:忘记|忘掉|清除))",
        r"\1\2",
        text,
        flags=re.IGNORECASE,
    )
    changes = []
    start = 0
    for segment in re.finditer(
        r"[^。！，,\n;；？?]+?(?:[?？]|(?<=[.!])(?=\s)|(?=[。！，,\n;；]|$))",
        merged,
    ):
        if reset := _reset_clause(segment[0].strip()):
            prefix = merged[start : segment.start()]
            if prefix.strip(" \t\n。！，,;；"):
                changes.append(prefix)
            changes.append(reset)
            start = segment.end()
    if not changes:
        return [text]
    if merged[start:].strip(" \t\n。！，,;；"):
        changes.append(merged[start:])
    return changes


def retractions(text: str) -> list[_Reset]:
    return [item for item in _changes(text) if isinstance(item, tuple)]


def preference_signal(text: str) -> bool:
    return bool(
        _matches(text) or _SKIP.search(text) or re.search(r"忘记|忘掉|清除偏好", text)
    )


class PreferenceEdits:
    """并发输入按字段合并。这里只记录作用域和字段名称，不记录用户值。"""

    def __init__(self, protected=()):
        self.protected = set(protected)
        self.committed: set[str] = set()

    def locked(self, scope: str, key: str) -> bool:
        return bool(
            self.protected.intersection(
                ("*/*", f"*/{key}", f"{scope}/*", f"{scope}/{key}")
            )
        )

    def clear(self, focus: str, keys: set[str]) -> None:
        scope = "*" if focus == "general" else focus
        self.committed.update(f"{scope}/{key}" for key in (keys or {"*"}))


class Preferences(BaseModel):
    confirmed: dict[str, dict[str, str]] = Field(default_factory=dict)
    pending: dict[str, tuple[str, str]] = Field(default_factory=dict)

    def discard(
        self, resets, *, location="any", edits: PreferenceEdits | None = None
    ) -> None:
        edits = edits or PreferenceEdits()
        for local, focus, keys in resets:
            if local and location == "user":
                continue
            edits.clear(focus, keys)
            for name, values in self.confirmed.items():
                if focus == "general" or name == focus:
                    for key in keys or list(values):
                        if not edits.locked(name, key):
                            values.pop(key, None)
            for token in list(self.pending):
                scope, _, key = token.partition("/")
                if (
                    (focus == "general" or focus == scope)
                    and (not keys or key in keys)
                    and not edits.locked(scope, key)
                ):
                    self.pending.pop(token)
        self.confirmed = {k: v for k, v in self.confirmed.items() if v}

    def observe(
        self,
        text: str,
        event: str,
        scope: str | None = None,
        *,
        location: Literal["user", "project", "any"] = "any",
        explicit_only: bool = False,
        edits: PreferenceEdits | None = None,
    ) -> None:
        edits = edits or PreferenceEdits()
        changes = _changes(text)
        previous = None
        for change in changes:
            if isinstance(change, tuple):
                self.discard([change], location=location, edits=edits)
                previous = change
            else:
                # 逗号连接的更正沿用项目和场景。跨句要重新指定，避免范围外溢。
                linked = (
                    previous if change.lstrip(" \t").startswith(("，", ",")) else None
                )
                self._observe_text(
                    change,
                    event,
                    scope,
                    location,
                    explicit_only or len(changes) > 1,
                    linked,
                    edits,
                )
                previous = None

    def _observe_text(self, text, event, scope, location, explicit_only, linked, edits):
        explicit = group_project = False
        for sentence in _SENTENCE.split(text):
            context = scope or "general"
            project = group_project
            if linked:
                project, focus, _ = linked
                if focus != "general":
                    context = focus
                linked = None
            temporary = False
            for index, clause in enumerate(_style_clauses(sentence)):
                if clause is None:
                    explicit = False
                    continue
                durable = bool(_DURABLE.search(clause))
                if _SKIP.search(clause):
                    explicit, temporary = False, True
                    continue
                if temporary and not durable:
                    continue
                temporary = False
                if _GLOBAL.search(clause):
                    project = group_project = False
                elif _PROJECT.search(clause):
                    # 句首的项目限定延续到后文，句内局部覆盖仅作用于本句。
                    project = True
                    if not index or durable:
                        group_project = True
                explicit = explicit or durable
                current = scenario(clause)
                if current != "general":
                    context = current
                if not explicit and (explicit_only or not _CORRECTION.search(clause)):
                    continue
                self._observe_clause(
                    clause, event, context, explicit, location, project, edits
                )

    def _observe_clause(
        self,
        text: str,
        event: str,
        context: str,
        explicit: bool,
        location: str,
        project: bool,
        edits: PreferenceEdits,
    ):
        negative = re.search(
            r"不要|别用|不用|不再|不喜欢|不需要|不想|禁止|\b(not|never|don't)\b",
            text,
            re.IGNORECASE,
        )
        for key, value in _matches(text).items():
            local = project or key in {"tests", "packages"}
            if location != "any" and local != (location == "project"):
                continue
            if key == "delegation" and not explicit:
                continue
            if edits.locked(context, key):
                continue
            name = f"{context}/{key}"
            if negative and key != "delegation":
                if explicit and self.confirmed.get(context, {}).get(key) == value:
                    self.confirmed[context].pop(key)
                self.pending.pop(name, None)
                if explicit:
                    edits.committed.add(name)
                continue
            old = self.pending.get(name)
            if explicit or (old and old[0] == value and old[1] != event):
                self.confirmed.setdefault(context, {})[key] = value
                self.pending.pop(name, None)
                edits.committed.add(name)
            else:
                self.pending[name] = value, event

    def update(self, scope: str, changes: dict[str, str | None]) -> None:
        """用户显式编辑优先，同时清除未确认的同项信号。"""
        choices = preference_choices()
        if any(
            k not in choices or (v is not None and v not in choices[k])
            for k, v in changes.items()
        ):
            raise ValueError("偏好名称或取值不受支持")
        values = self.confirmed.setdefault(scope, {})
        for key, value in changes.items():
            self.pending.pop(f"{scope}/{key}", None)
            if value is None:
                values.pop(key, None)
            else:
                values[key] = value
        if not values:
            del self.confirmed[scope]

    def effective(self, scope: str) -> dict[str, str]:
        data = {**self.confirmed.get("general", {}), **self.confirmed.get(scope, {})}
        return {k: v for k, v in data.items() if v in _PATTERNS.get(k, {})}

    def values(self, scope: str = "general") -> list[str]:
        return list(self.effective(scope).values())

    def hint(
        self, text: str, scope: str | None = None, *, preview_resets: bool = True
    ) -> str:
        if private(text):
            return ""
        prefs = self
        if preview_resets and (resets := retractions(text)):
            prefs = self.model_copy(deep=True)
            prefs.discard(resets)
        values = prefs.effective(scope or scenario(text))
        # 分工由调度器执行，避免当轮明确要求并行时与提示冲突。
        values.pop("delegation", None)
        for sentence in _SENTENCE.split(text):
            for clause in _style_clauses(sentence):
                if clause is None:
                    continue
                for key in _matches(clause):
                    values.pop(key, None)
                if _EXACT_REPLY.search(clause):
                    for key in ("format", "length", "order", "location", "review"):
                        values.pop(key, None)
        if not values:
            return ""
        layout = _PRESENTATION.get(values.get("format", ""))
        hint = "用户习惯（本次明确要求优先）：" + "、".join(values.values())
        return f"{hint}。{layout}" if layout else hint
