"""用部署后的真实 HTTP 服务核对目标页面，网址只用于验收。"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

import httpx

from .research import canonical

PAGES = (
    (
        "Python tomllib added in version standard library",
        ("https://docs.python.org/3/library/tomllib.html",),
    ),
    (
        "MDN HTTP status code 429",
        ("https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Status/429",),
    ),
    (
        "NASA Jupiter facts length of day",
        ("https://science.nasa.gov/jupiter/jupiter-facts/",),
    ),
    (
        "Angkor UNESCO World Heritage Centre Cambodia",
        ("https://whc.unesco.org/en/list/668/",),
    ),
    (
        "中国博物馆协会 官网",
        (
            "https://chinamuseum.org.cn/",
            "https://www.chinamuseum.org.cn/",
        ),
    ),
    ("故宫博物院 开放时间", ("https://www.dpm.org.cn/Visit.html",)),
    ("国务院政策文件库", ("https://sousuo.www.gov.cn/zcwjk/",)),
    (
        "香港故宫文化博物馆 开放时间",
        (
            "https://www.hkpm.org.hk/sc/visit/plan-your-visit",
            "https://www.hkpm.org.hk/tc/visit/plan-your-visit",
        ),
    ),
)


# 仅在目标页面的实际摘录中核对特征词。两道入口问题没有预设的事实词句。
_FACTS = {
    0: r"(?<![\d.])3\.11(?!\d)",
    1: r"\btoo\s+many\s+requests\b",
    2: r"(?<![\d.])9\.9\s+hours\b",
    3: r"(?<![\d.])400\s*(?:km\s*[²2]|square\s+kilo(?:meters|metres))\b",
    5: r"开放入馆时间\s*[:：]?\s*0?8[:：]30(?!\d)",
    7: r"上午\s*10\s*[時时]",
}


def fact_hit(index: int, excerpt: str) -> bool | None:
    pattern = _FACTS.get(index)
    return bool(re.search(pattern, excerpt, re.IGNORECASE)) if pattern else None


def assess(report: dict, expected: tuple[str, ...]) -> tuple[int, int]:
    targets = {url.rstrip("/") for url in expected}
    for field in ("sources", "links"):
        for rank, item in enumerate(report.get(field, [])[:6], 1):
            parsed = canonical(item["url"])
            if (
                not parsed
                or parsed[1] != item.get("host")
                or parsed[0].rstrip("/") not in targets
            ):
                continue
            if field == "links":
                return 0, rank
            if item.get("excerpt", "").strip():
                return rank, 0
    return 0, 0


def probe(client: httpx.Client, *, targeted: bool = False, deep: bool = False) -> dict:
    rows = []
    for index, (question, targets) in enumerate(PAGES):
        payload = {"queries": [question], "limit": 6}
        if deep:
            payload["depth"] = "deep"
        if targeted:
            host = urlsplit(targets[0]).hostname
            payload.update(domains=[host.removeprefix("www.")], depth="deep")
        response = client.post("/v1/search", json=payload)
        response.raise_for_status()
        report = response.json()
        rank, link = assess(report, targets)
        attempts = report["attempts"]
        calls = report["calls"]
        reads = report.get("reads", [])
        reading_calls = sum(item["calls"] for item in reads)
        if not (
            0 <= calls <= 12
            and len(reads) <= 2
            and all(item["calls"] in (1, 2) for item in reads)
            and len(attempts) + reading_calls <= calls
        ):
            raise ValueError("上游检索回执无效")
        available = any(a["status"] != "error" for a in attempts)
        if (rank or link) and not available:
            raise ValueError("缺少可用的上游检索回执")
        evidence = report["sources"][rank - 1] if rank else {}
        rows.append(
            {
                "question": question,
                "retrieved_at": report["retrieved_at"],
                "rank": rank,
                "fact": fact_hit(index, evidence.get("excerpt", "")),
                "passage": evidence.get("kind") == "passage",
                "reading_calls": reading_calls,
                "link": link,
                "calls": calls,
                "unavailable": not available,
                "warnings": len(report["warnings"]),
            }
        )
    return {
        "total": len(rows),
        "fact_total": len(_FACTS),
        "facts": sum(v["fact"] is True for v in rows),
        "passages": sum(v["passage"] for v in rows),
        "reading_calls": sum(v["reading_calls"] for v in rows),
        "found": sum(bool(v["rank"]) for v in rows),
        "links": sum(bool(v["link"]) for v in rows),
        "unavailable": sum(v["unavailable"] for v in rows),
        "upstream": sum(v["calls"] for v in rows),
        "rows": rows,
    }


# 只给聊天接口发送自然问句。标注、答案检查和目标页核对均在客户端执行。
_QUESTIONS = {
    0: "Which Python version added tomllib to the standard library?",
    1: "According to MDN, what is the name of HTTP status code 429?",
    2: "According to NASA, how many hours does one day on Jupiter take?",
    3: "According to UNESCO, roughly how many square kilometres does Angkor cover?",
    5: "北京故宫博物院官网列出的常规开放入馆时间是几点？",
    7: "香港故宫文化博物馆官网列出的星期三常规开馆时间是几点？",
}
_ANSWER = {
    **_FACTS,
    2: r"(?<![\d.])9\.9\s*(?:hours|小[时時])",
    3: r"(?<![\d.])400\s*(?:km\s*[²2]|square\s+kilo(?:meters|metres)|平方公里|平方千米)",
    5: r"(?<!\d)0?8\s*(?:[:：]\s*30(?!\d)|[点點时時]\s*半)",
    7: r"(?<!\d)(?:10\s*(?:[点點时時]|[:：]\s*00(?!\d))|上午十[點点时時])",
}


def check_answer(index: int, data: dict) -> dict:
    answer = data["answer"]
    calls = data["search_calls"]
    searched_at = data.get("searched_at")
    state = data.get("search_status", "unknown")
    model_calls = data.get("model_calls")
    if not 0 <= calls <= 12:
        raise ValueError("检索调用次数无效")
    answer_hit = bool(re.search(_ANSWER[index], answer, re.IGNORECASE))
    # 没有诊断字段的旧服务不能推断为未命中。只保留计数和布尔值，不存储网页文本。
    inputs = data.get("model_evidence")
    input_target = input_fact = None
    if inputs is not None:
        if not isinstance(inputs, list) or (inputs and (not calls or not model_calls)):
            raise ValueError("模型输入与调用回执不一致")
        input_target = input_fact = False
        for item in inputs:
            if assess({"sources": [item]}, PAGES[index][1])[0]:
                input_target = True
                if fact_hit(index, item["excerpt"]):
                    input_fact = True
                    break
    target = evidence_hit = False
    kind = None
    for source in data["citations"]:
        sid = source["id"]
        if not re.fullmatch(r"S[1-9]\d*", sid) or f"[{sid}]" not in answer.upper():
            continue
        rank, _ = assess({"sources": [source]}, PAGES[index][1])
        if rank:
            target = True
            if fact_hit(index, source["excerpt"]):
                evidence_hit = True
                kind = source["kind"]
                break
    return {
        "index": index,
        "input_count": len(inputs) if inputs is not None else None,
        "input_target": input_target,
        "input_fact": input_fact,
        "answer_hit": answer_hit,
        "target_cited": target,
        "evidence_hit": evidence_hit,
        "search_status": state,
        "model_calls": model_calls,
        "joint": bool(
            answer_hit
            and evidence_hit
            and calls
            and searched_at
            and (model_calls is None or model_calls > 0)
            and state in {"unknown", "evidence", "partial"}
        ),
        "kind": kind,
        "calls": calls,
        "searched_at": searched_at,
        "warnings": len(data["warnings"]),
    }


def probe_answers(
    client: httpx.Client, *, targeted: bool = False, model_evidence: bool = False
) -> dict:
    rows = []
    path = "/v1/chat?include_model_evidence=true" if model_evidence else "/v1/chat"
    for index, question in _QUESTIONS.items():
        options = {"depth": "deep", "limit": 6}
        if targeted:
            host = urlsplit(PAGES[index][1][0]).hostname
            options["domains"] = [host.removeprefix("www.")]
        payload = {
            "message": question,
            "temporary": True,
            "search": "required",
            "search_options": options,
        }
        try:
            response = client.post(path, json=payload)
        except httpx.TimeoutException:
            rows.append({"index": index, "error": "timeout"})
            continue
        if response.status_code in (500, 502, 503, 504):
            rows.append({"index": index, "error": str(response.status_code)})
            continue
        response.raise_for_status()
        rows.append(check_answer(index, response.json()))
    return {
        "total": len(rows),
        "failed": sum("error" in v for v in rows),
        "unavailable": sum(v.get("search_status") == "unavailable" for v in rows),
        "no_model": sum(v.get("model_calls") == 0 for v in rows),
        "model_calls": sum(v.get("model_calls") or 0 for v in rows),
        "unknown_calls": sum(v.get("model_calls") is None for v in rows),
        "input_known": sum(v.get("input_count") is not None for v in rows),
        "input_target": sum(v.get("input_target") is True for v in rows),
        "input_fact": sum(v.get("input_fact") is True for v in rows),
        "upstream": sum(v.get("calls", 0) for v in rows),
        "rows": rows,
        **{
            name: sum(bool(v.get(name)) for v in rows)
            for name in ("answer_hit", "target_cited", "evidence_hit", "joint")
        },
    }


def main():
    import argparse
    import json
    import os
    from pathlib import Path

    from .verify import endpoint

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base",
        type=endpoint,
        default=os.environ.get("MEW_WEB_BASE_URL", "http://127.0.0.1:8080"),
    )
    parser.add_argument(
        "--targeted", action="store_true", help="限定目标站点并启用深度检索"
    )
    parser.add_argument(
        "--deep", action="store_true", help="无需限定域名，使用深度检索"
    )
    parser.add_argument(
        "--require-facts", action="store_true", help="额外要求命中六条事实词句"
    )
    parser.add_argument(
        "--answers",
        action="store_true",
        help="改为六道临时联网问答，将调用模型，可能计费",
    )
    parser.add_argument(
        "--model-evidence",
        action="store_true",
        help="额外核对发送给模型的来源和事实，仅限临时问答",
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.model_evidence and not args.answers:
        parser.error("--model-evidence 必须与 --answers 同时使用")
    if args.answers and args.require_facts:
        parser.error("联网问答已包含答案与证据核对，无需使用 --require-facts")
    token = os.environ.get("MEW_WEB_USER_TOKEN")
    if not token or not token.isascii() or not token.isprintable():
        parser.error("请为验收进程提供有效的 MEW_WEB_USER_TOKEN")
    if args.output.exists():
        parser.error("输出文件已存在")
    try:
        with httpx.Client(
            base_url=args.base,
            headers={"Authorization": f"Bearer {token}"},
            timeout=140 if args.answers else 90,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            if args.answers:
                result = probe_answers(
                    client, targeted=args.targeted, model_evidence=args.model_evidence
                )
                result["model_evidence"] = args.model_evidence
            else:
                result = probe(client, targeted=args.targeted, deep=args.deep)
        result["answers"] = args.answers
        result["deep"] = args.targeted or args.deep or args.answers
        result["targeted"] = args.targeted
        with args.output.open("x", encoding="utf8") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
    except (OSError, ValueError, httpx.HTTPError, KeyError, TypeError):
        parser.error("实时检索未完成，请检查服务地址、访问令牌和输出路径")
    if args.answers:
        print(
            f"共 {result['total']} 题，回答命中 {result['answer_hit']}，"
            f"引用目标页 {result['target_cited']}，引用有依据 {result['evidence_hit']}，"
            f"三者同时通过 {result['joint']}，HTTP 错误或超时 {result['failed']}，"
            f"搜索源不可用 {result['unavailable']}，未调用模型 {result['no_model']}，"
            f"已记录模型请求 {result['model_calls']} 次，用量未知 {result['unknown_calls']} 题。"
        )
        if args.model_evidence:
            print(
                f"可核对输入 {result['input_known']} 题，"
                f"模型输入含目标页 {result['input_target']} 题，"
                f"含目标页事实 {result['input_fact']} 题。"
            )
        return int(
            result["joint"] != result["total"]
            or (args.model_evidence and result["input_fact"] != result["total"])
        )
    print(
        f"共 {result['total']} 题，目标页带摘录 {result['found']}，"
        f"仅有入口链接 {result['links']}，服务不可用 {result['unavailable']}，"
        f"目标页正文 {result['passages']}，事实词句 {result['facts']}/{result['fact_total']}，"
        f"上游请求 {result['upstream']} 次，其中清单补读 {result['reading_calls']} 次。"
    )
    return int(
        result["found"] != result["total"]
        or (args.require_facts and result["facts"] != result["fact_total"])
    )


if __name__ == "__main__":
    raise SystemExit(main())
