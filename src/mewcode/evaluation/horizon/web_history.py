"""用专用测试账号跑三段真实联网会话。会产生搜索、模型调用和会话记录。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import httpx

from mewcode.web.grounding import CITE
from mewcode.web.research import canonical


@dataclass(frozen=True)
class Fact:
    prompt: str
    domain: str
    year: int
    subject: str
    event: str


@dataclass(frozen=True)
class Story:
    topic: str
    facts: tuple[Fact, Fact]
    compare: str


STORIES = (
    Story(
        "web",
        (
            Fact(
                "According to CERN, in what year was the World Wide Web invented?",
                "home.cern",
                1989,
                r"\b(?:World Wide Web|WWW|Web)\b|万维网",
                r"invent|propos|发明|提出",
            ),
            Fact(
                "According to W3C, what year was the World Wide Web Consortium founded?",
                "w3.org",
                1994,
                r"\b(?:World Wide Web Consortium|W3C)\b|万维网联盟",
                r"found|establish|creat|成立|创立|创建",
            ),
        ),
        "For the Web invention and W3C founding, write a timeline from earliest "
        "to latest. Give each event and year in a separate sentence with a fresh "
        "citation from its official source.",
    ),
    Story(
        "space",
        (
            Fact(
                "According to ESA, in what year did the James Webb Space Telescope launch?",
                "esa.int",
                2021,
                r"\bWebb\b|\bJWST\b|韦伯",
                r"launch|liftoff|lifted off|发射|升空",
            ),
            Fact(
                "According to NASA, what year was the Hubble Space Telescope launched?",
                "nasa.gov",
                1990,
                r"\bHubble\b|\bHST\b|哈勃",
                r"launch|liftoff|lifted off|发射|升空",
            ),
        ),
        "Order the Webb and Hubble launches from earliest to latest. Use one "
        "sentence per telescope with its name, launch year and a fresh citation "
        "from the corresponding space agency.",
    ),
    Story(
        "museums",
        (
            Fact(
                "请查上海博物馆官网，上海博物馆创建于哪一年？",
                "shanghaimuseum.net",
                1952,
                r"上海博物馆|上海博物館|Shanghai Museum",
                r"创建|創建|成立|建于|建於|创立|found|establish",
            ),
            Fact(
                "请查中国国家博物馆官网，其前身国立历史博物馆筹备处成立于哪一年？",
                "chnmuseum.cn",
                1912,
                r"国立历史博物馆筹备处|國立歷史博物館籌備處",
                r"创建|成立|设立|创立|設立",
            ),
        ),
        "请把上海博物馆创建和国立历史博物馆筹备处成立这两件事按从早到晚排列。"
        "每件事各写一句，写明机构名称、事件和年份，分别重新引用对应的博物馆官网。",
    ),
)

_NEGATIVE = re.compile(
    r"不确定|无法|并非|没有|未能|不能|未确认|\b(?:not|no|cannot|unknown|unclear)\b",
    re.IGNORECASE,
)
_YEAR = re.compile(r"(?<!\d)(?:1[0-9]{3}|20[0-9]{2})(?!\d)")
_SENTENCE = re.compile(r"[。；;!！?？\n]|(?<=\])\.|(?<!\d)\.(?=\s|$)|(?<=\d)\.(?!\d)")


def _matches(fact: Fact, text: str) -> bool:
    return bool(
        re.search(fact.subject, text, re.IGNORECASE)
        and re.search(fact.event, text, re.IGNORECASE)
        and str(fact.year) in _YEAR.findall(text)
        and not _NEGATIVE.search(text)
    )


def _supports(fact: Fact, source: dict) -> bool:
    parsed = canonical(source["url"])
    if not parsed or parsed[1] != source["host"]:
        return False
    if parsed[1] != fact.domain and not parsed[1].endswith("." + fact.domain):
        return False
    # 日期必须出现在实际摘录中，标题只用于辅助定位事件。
    return any(
        str(fact.year) in _YEAR.findall(sentence)
        and _matches(fact, source["title"] + " " + sentence)
        for sentence in _SENTENCE.split(source["excerpt"])
    )


def assess(facts: tuple[Fact, ...], data: dict) -> dict:
    """各事实须独立通过，不能互借年份、引用或上一轮的检索计数。"""
    answer = data["answer"]
    citations = {s["id"]: s for s in data["citations"]}
    searches = data["search_calls"]
    valid = (
        searches > 0
        and bool(data["searched_at"])
        and data["search_status"] in {"evidence", "partial"}
        and set(_YEAR.findall(answer)) == {str(fact.year) for fact in facts}
        and len(citations) == len(data["citations"])
        and all(f"S{i}" in citations for i in CITE.findall(answer))
    )
    sentences = _SENTENCE.split(answer)
    positions = []
    records = []
    for fact in sorted(facts, key=lambda f: f.year):
        hits = [
            i
            for i, sentence in enumerate(sentences)
            if _matches(fact, sentence)
            and set(_YEAR.findall(sentence)) == {str(fact.year)}
        ]
        sources = {key for key, doc in citations.items() if _supports(fact, doc)}
        joined = [
            i
            for i in hits
            if any(f"S{key}" in sources for key in CITE.findall(sentences[i]))
        ]
        if joined:
            positions.append(joined[0])
        records.append(
            {"answer_hit": bool(hits), "source": bool(sources), "linked": bool(joined)}
        )
    complete = len(positions) == len(facts)
    ordered = complete and positions == sorted(set(positions))
    return {
        "search_calls": searches,
        "model_calls": data["model_calls"],
        "search_status": data["search_status"],
        "answer_digest": hashlib.sha256(answer.encode()).hexdigest(),
        "facts": records,
        "ordered": ordered,
        "passed": valid and ordered,
    }


def probe(client: httpx.Client) -> dict:
    rows = []
    seen = set()
    for story in STORIES:
        conversation = None
        aborted = False
        for turn, question in enumerate(
            [f.prompt for f in story.facts] + [story.compare]
        ):
            row = {"topic": story.topic, "turn": turn + 1, "passed": False}
            rows.append(row)
            if aborted:
                row["skipped"] = True
                continue
            facts = (story.facts[turn],) if turn < 2 else story.facts
            payload = {
                "message": question,
                "search": "required",
                "search_options": {
                    "domains": [fact.domain for fact in facts],
                    "limit": 6,
                    "depth": "deep",
                },
            }
            if conversation:
                payload["conversation_id"] = conversation
            try:
                response = client.post("/v1/chat", json=payload)
                response.raise_for_status()
                data = response.json()
                ident = str(UUID(data["conversation_id"]))
                if conversation is None:
                    if ident in seen:
                        raise ValueError("话题间复用了会话")
                    seen.add(ident)
                    conversation = ident
                if ident != conversation:
                    raise ValueError("会话发生变化")
                row.update(assess(facts, data))
            except httpx.HTTPStatusError as exc:
                row["error"] = str(exc.response.status_code)
            except httpx.RequestError:
                row["error"] = "network"
            except (ValueError, KeyError, TypeError, AttributeError):
                row["error"] = "invalid_response"
            aborted = "error" in row
    return {
        "total": len(rows),
        "passed": sum(r["passed"] for r in rows),
        "stories_passed": sum(
            all(r["passed"] for r in rows if r["topic"] == story.topic)
            for story in STORIES
        ),
        "skipped": sum(r.get("skipped", False) for r in rows),
        "unknown_calls": sum(
            r.get("model_calls") is None and not r.get("skipped") for r in rows
        ),
        "upstream": sum(r.get("search_calls", 0) for r in rows),
        "model_calls": sum(r.get("model_calls") or 0 for r in rows),
        "rows": rows,
    }


def main():
    from mewcode.web.verify import endpoint

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base",
        type=endpoint,
        default=os.environ.get("MEW_WEB_BASE_URL", "http://127.0.0.1:8080"),
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    token = os.environ.get("MEW_WEB_USER_TOKEN")
    if not token or not token.isascii() or not token.isprintable():
        parser.error("请提供测试账号的 MEW_WEB_USER_TOKEN")
    if args.output.exists():
        parser.error("输出文件已存在")
    with httpx.Client(
        base_url=args.base,
        headers={"Authorization": f"Bearer {token}"},
        trust_env=False,
        follow_redirects=False,
        timeout=140,
    ) as client:
        result = probe(client)
    with args.output.open("x", encoding="utf8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2)
    print(
        f"逐轮 {result['passed']}/{result['total']}，完整会话 "
        f"{result['stories_passed']}/{len(STORIES)}，已知上游请求 {result['upstream']}，"
        f"模型请求 {result['model_calls']}，用量未知 {result['unknown_calls']} 轮，"
        f"中断后跳过 {result['skipped']} 轮。"
    )
    return int(result["passed"] != result["total"])


if __name__ == "__main__":
    raise SystemExit(main())
