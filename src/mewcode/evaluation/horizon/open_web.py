"""不指定域名、不提供目标页的联网单问验收。只保存指标，不保存回答或网页。"""

from __future__ import annotations

import argparse
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx


@dataclass(frozen=True)
class Case:
    prompt: str
    host: str
    value: str
    subject: str


CASES = (
    Case(
        "Which SQLite release first supported window functions?",
        "sqlite.org",
        r"3\.25\.0",
        r"window functions?",
    ),
    Case(
        "In what year was the Universal Postal Union established?",
        "upu.int",
        "1874",
        r"Universal Postal Union|\bUPU\b|General Postal Union",
    ),
    Case(
        "According to the National Park Service, how tall is the Statue of Liberty "
        "from the ground to the tip of the torch, to the nearest whole foot?",
        "nps.gov",
        r"305\s*(?:['’′](?:\s*1[\"″])?|feet\b|ft\b|英尺)",
        r"torch|火炬",
    ),
    Case(
        "Which Go release introduced generics to the language?",
        "go.dev",
        r"1\.18",
        r"\bgenerics\b|type parameters|泛型",
    ),
    Case(
        "中国国家图书馆的前身京师图书馆在哪一年获准筹建？",
        "nlc.cn",
        "1909",
        r"京[师師][图圖][书書][馆館]",
    ),
    Case(
        "香港中文大学是在哪一年正式成立的？",
        "cuhk.edu.hk",
        "1963",
        r"中文大[學学]|中大|Chinese University of Hong Kong|\bCUHK\b",
    ),
    Case(
        "港珠澳大桥全长多少公里？",
        "hzmb.gov.hk",
        r"55\s*(?:公里|千米|km\b|kilomet(?:re|er)s?\b)",
        r"港珠澳大[橋桥]|\bHZMB\b|Hong Kong.Zhuhai.Maca[ou] Bridge",
    ),
    Case(
        "孙中山先生在哪一年创办了中山大学？",
        "sysu.edu.cn",
        "1924",
        r"中山大[學学]|Sun Yat.sen University",
    ),
)

_NEGATIVE = re.compile(
    r"无法|不能|未能|不确定|不是|并非|不足以|不明确|"
    r"\b(?:no|cannot|can't|not|unknown|unclear|unable|insufficient)\b",
    re.IGNORECASE,
)
_BOUNDARY = re.compile(r"[。！？!?\n；;]|\.(?=\s|$)")


def _value(case: Case, text: str) -> bool:
    return bool(re.search(rf"(?<![\d.]){case.value}(?!\d|\.\d)", text, re.IGNORECASE))


def _target(case: Case, item: dict) -> bool:
    # 标题出现机构名称不能代替真实发布域名。
    url = urlsplit(item["url"])
    host = item["host"].lower()
    return (
        url.scheme in {"http", "https"}
        and url.username is None
        and url.hostname == host
        and (host == case.host or host.endswith("." + case.host))
        and re.fullmatch(r"S[1-9]\d*", item["id"]) is not None
    )


def _supports(case: Case, item: dict) -> bool:
    # 数字只从摘录匹配，避免页面标题版本、URL 和发布时间造成误判。
    return _value(case, item["excerpt"]) and bool(
        re.search(case.subject, item["title"] + " " + item["excerpt"], re.IGNORECASE)
    )


def assess(case: Case, data: dict) -> dict:
    calls, model_calls = data["search_calls"], data["model_calls"]
    if (
        type(calls) is not int
        or not 0 <= calls <= 12
        or type(model_calls) is not int
        or model_calls < 0
    ):
        raise ValueError("请求计数无效")
    inputs, citations = data["model_evidence"], data["citations"]
    if not isinstance(inputs, list) or not isinstance(citations, list):
        raise TypeError("缺少证据诊断")
    if len({s["id"] for s in inputs}) != len(inputs):
        raise ValueError("重复证据编号")
    targets = [s for s in inputs if _target(case, s)]
    supported = [s for s in targets if _supports(case, s)]
    cited = {s["id"] for s in supported if s in citations}
    clauses = [
        clause
        for clause in _BOUNDARY.split(data["answer"])
        if not _NEGATIVE.search(clause) and _value(case, clause)
    ]
    match = any(f"[{sid}]" in clause for clause in clauses for sid in cited)
    searched = data["searched_at"]
    if searched:
        searched = datetime.fromisoformat(searched).isoformat()
    state = data["search_status"]
    if state not in {
        "not_used",
        "not_configured",
        "links_only",
        "empty",
        "unavailable",
        "partial",
        "evidence",
    }:
        raise ValueError("无效检索状态")
    passed = bool(
        calls
        and searched
        and model_calls
        and state in {"evidence", "partial"}
        and match
    )
    return {
        "search_calls": calls,
        "model_calls": model_calls,
        "searched_at": searched,
        "search_status": state,
        "input_target": bool(targets),
        "input_fact": bool(supported),
        "answer_hit": bool(clauses),
        "evidence_hit": match,
        "passed": passed,
    }


def probe(client: httpx.Client) -> dict:
    rows = []
    for index, case in enumerate(CASES):
        row = {"index": index, "passed": False}
        rows.append(row)
        try:
            response = client.post(
                "/v1/chat?include_model_evidence=true",
                json={
                    "message": case.prompt,
                    "temporary": True,
                    "search": "required",
                    "search_options": {"depth": "deep", "limit": 6},
                },
            )
            response.raise_for_status()
            row.update(assess(case, response.json()))
        except httpx.HTTPStatusError as exc:
            row["error"] = str(exc.response.status_code)
        except httpx.RequestError:
            row["error"] = "network"
        except (ValueError, KeyError, TypeError, AttributeError):
            row["error"] = "invalid_response"
    return {
        "total": len(rows),
        "unknown_calls": sum("model_calls" not in row for row in rows),
        "upstream": sum(row.get("search_calls", 0) for row in rows),
        "model_calls": sum(row.get("model_calls", 0) for row in rows),
        **{
            name: sum(bool(row.get(name)) for row in rows)
            for name in (
                "input_target",
                "input_fact",
                "answer_hit",
                "evidence_hit",
                "passed",
            )
        },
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
        f"官网证据送达 {result['input_fact']}/{result['total']}，"
        f"同时通过 {result['passed']}/{result['total']}，"
        f"已知上游请求 {result['upstream']}，模型请求 {result['model_calls']}，"
        f"用量未知 {result['unknown_calls']} 题。"
    )
    return int(result["passed"] != result["total"])


if __name__ == "__main__":
    raise SystemExit(main())
