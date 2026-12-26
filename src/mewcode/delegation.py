"""识别本次分工要求，并为显式习惯沿用同一组拒绝委派的表达。"""

from __future__ import annotations

import re

_UNIT = r"(?:(?:sub[- ]?)?agents?|delegation|parallelism)\b"
# “不要使用代理服务器”约束网络连接，与工作分配无关。
SOLO_PATTERN = (
    r"(?:不要|不允许|不准|不得|禁止|不用|别用|别开|别派|别让|别启动|别安排|无需|不需要|不必)"
    r"[^。！？\n，,；;]{0,16}(?:并行|分工|委派|智能体|(?:子|多)代理|"
    r"代理(?!服务器|地址|端口|软件|配置|设置|协议)|agent)"
    r"|单(?:个)?(?:智能体|agent)|独自完成|由你独立完成|单人执行|单独执行|只用主(?:智能体|代理|agent)"
    r"|(?<![a-z])(?:no|without|do not|don't|don’t|never|avoid)\s+"
    r"(?:(?:use|using|start|create|spawn|spawning|calling|call|launch|launching|delegate to)\s+)?"
    rf"(?:(?:any|more|other|additional|the|a|another|new)\s+){{0,3}}{_UNIT}"
    r"|(?<![a-z])(?:do not|don't|don’t|never) delegate\b"
    r"|\bsingle[- ]agent\b|\bonly use (?:the )?main agent\b"
)
NO_TEAM = re.compile(SOLO_PATTERN, re.IGNORECASE | re.ASCII)
WAIT = re.compile(
    r"等(?:待)?我(?:确认|批准|同意|审核)|逐步等我|征得我的?(?:同意|批准)|"
    r"我(?:批准|确认|同意)(?:之)?后(?:再|才)|"
    r"\b(?:wait for (?:my )?(?:approval|confirmation)|after I approve|once I confirm)\b",
    re.IGNORECASE,
)
_EXPLAIN = re.compile(
    r"^\s*(?:(?:请你?|麻烦你?)?(?:帮我)?(?:解释|讲解|说明|介绍|举例|如何|怎么|为什么)|"
    r"(?:please\s+)?(?:explain|describe|how|what|why)\b)",
    re.IGNORECASE,
)
_REQUEST = re.compile(
    r"(?:^|[\s，。？！；,;!?]|请你?|帮我|麻烦|本次|这次|现在|然后|同时|再|希望你?)"
    r"(?:请|让|使用|用|派出?|开启|启用|调用|安排|启动)\s*"
    r"(?:[一二两三四五六七八九十几多\d]+[个名位]?)?(?:独立的?)?"
    r"(?:子智能体|多智能体|多代理|子代理|智能体|sub[- ]?agents?)"
    r"(?!(?:的|设置|配置|功能|接口|模块|按钮|调度器|团队))"
    r"|(?:并行|分头)(?:排查|调查|审查|检查|实现)"
    r"|\b(?:use|spawn|launch|delegate to)\s+"
    r"(?:(?:a|an|one|two|three|four|multiple|several|the|\d+)\s+)?"
    r"(?:(?:independent|parallel|separate|other)\s+)?(?:sub[- ]?)?agents?\b"
    r"(?!\s+(?:API|SDK|module|system|service|tool|feature|config)\b)",
    re.IGNORECASE,
)
_QUOTE = re.compile(
    r"```[\s\S]*?(?:```|$)|~~~[\s\S]*?(?:~~~|$)|"
    r"`[^`\n]*`|“[^”\n]*”|「[^」\n]*」|"
    r"\"[^\"\n]*\"|(?<![a-zA-Z])'[^'\n]*'"
)
_MENTION = re.compile(r"智能体|代理|分工|委派|并行|分头|agents?\b", re.IGNORECASE)


def requested_line_edit(prompt: str) -> bool:
    """用户限定一行时优先提供行号，避免用一行内容替换整个函数或配置块。"""
    for clause in re.split(r"[。！？.!?\n,，;；]", prompt):
        if re.search(
            r"不要|禁止|无需|不必|不应|别|不能|不[只仅]|不限|\b(?:not|never|avoid|don['’]t)\b",
            clause,
            re.IGNORECASE,
        ):
            continue
        if re.search(
            r"(?:只(?:需|能)?|仅(?:需|能)?|限于)\s*(?:修改|改动?|更改|替换|更新)"
            r"\s*(?:第\s*\d+|一|1)\s*行"
            r"|\b(?:(?:only|just)\s+(?:edit|change|update|replace)"
            r"|(?:edit|change|update|replace)\s+(?:only|just))"
            r"\s+(?:(?:one|1|a single)\s+line|line\s+\d+)\b",
            clause,
            re.IGNORECASE,
        ):
            return True
    return False


def without_examples(text: str) -> str:
    """不让引文和代码里的分工命令申请额外调用，保留引号中的普通文件名。"""

    def replace(match):
        item = match[0]
        if item.startswith(("```", "~~~")) or (
            _MENTION.search(item) and _REQUEST.search(item[1:-1])
        ):
            return " "
        return item

    return _QUOTE.sub(replace, text)


def explanation_only(text: str) -> bool:
    return bool(_EXPLAIN.match(text)) and not re.search(
        r"(?:然后|同时|再|并(?:且)?)(?:实际|直接)?(?:实现|修改|修复|开发|重构)|"
        r"\b(?:then|and)\s+(?:implement|fix|build|edit|update)\b",
        text,
        re.IGNORECASE,
    )


def requested(text: str) -> bool:
    for match in _REQUEST.finditer(text):
        prefix = text[max(0, match.start() - 32) : match.start()]
        if re.search(
            r"必要时|按需|视情况|如果(?:有必要|需要)|取决于|"
            r"\b(?:if (?:needed|necessary|useful)|when appropriate|as needed)\b",
            text[max(0, match.start() - 24) : match.end() + 24],
            re.IGNORECASE,
        ):
            continue
        if re.search(
            r"如何|能否|怎么|是否|支持|配置|功能|指南|"
            r"\b(?:how to|to|can|should|whether|support|that)\s*$",
            prefix,
            re.IGNORECASE,
        ):
            continue
        return True
    return False
