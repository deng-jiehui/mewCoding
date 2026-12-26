"""用部署后的真实 HTTP 服务核对目标页面，网址只用于验收。"""

from __future__ import annotations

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


def probe(client: httpx.Client, *, targeted: bool = False) -> dict:
    rows = []
    for question, targets in PAGES:
        payload = {"queries": [question], "limit": 6}
        if targeted:
            host = urlsplit(targets[0]).hostname
            payload.update(domains=[host.removeprefix("www.")], depth="deep")
        response = client.post("/v1/search", json=payload)
        response.raise_for_status()
        report = response.json()
        rank, link = assess(report, targets)
        attempts = report["attempts"]
        calls = report["calls"]
        if not (0 <= calls <= 12 and len(attempts) <= calls):
            raise ValueError("上游检索回执无效")
        available = any(a["status"] != "error" for a in attempts)
        if (rank or link) and not available:
            raise ValueError("缺少可用的上游检索回执")
        rows.append(
            {
                "question": question,
                "retrieved_at": report["retrieved_at"],
                "rank": rank,
                "link": link,
                "calls": calls,
                "unavailable": not available,
                "warnings": len(report["warnings"]),
            }
        )
    return {
        "total": len(rows),
        "found": sum(bool(v["rank"]) for v in rows),
        "links": sum(bool(v["link"]) for v in rows),
        "unavailable": sum(v["unavailable"] for v in rows),
        "upstream": sum(v["calls"] for v in rows),
        "rows": rows,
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
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    token = os.environ.get("MEW_WEB_USER_TOKEN")
    if not token or not token.isascii() or not token.isprintable():
        parser.error("请为验收进程提供有效的 MEW_WEB_USER_TOKEN")
    if args.output.exists():
        parser.error("输出文件已存在")
    try:
        with httpx.Client(
            base_url=args.base,
            headers={"Authorization": f"Bearer {token}"},
            timeout=90,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            result = probe(client, targeted=args.targeted)
        result["targeted"] = args.targeted
        with args.output.open("x", encoding="utf8") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
    except (OSError, ValueError, httpx.HTTPError, KeyError, TypeError):
        parser.error("实时检索未完成，请检查服务地址、访问令牌和输出路径")
    print(
        f"共 {result['total']} 题，目标页带摘录 {result['found']}，"
        f"仅有入口链接 {result['links']}，服务不可用 {result['unavailable']}，"
        f"上游请求 {result['upstream']} 次。"
    )
    return int(result["found"] != result["total"])


if __name__ == "__main__":
    raise SystemExit(main())
