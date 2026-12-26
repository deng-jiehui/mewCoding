"""通过 /v1/search 验证独立站点召回，不调用语言模型。部署端配置的检索源可能收费。"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from mewcode.web.research import domain
from mewcode.web.verify import endpoint

CASES = (
    ("TypeScript narrowing handbook", "typescriptlang.org"),
    ("Rust ownership book", "doc.rust-lang.org"),
    ("European Southern Observatory Extremely Large Telescope", "eso.org"),
    ("United Nations Sustainable Development Goals", "sdgs.un.org"),
    ("World Bank Open Data", "data.worldbank.org"),
    ("CERN Large Hadron Collider", "home.cern"),
    ("敦煌研究院 官网", "dha.ac.cn"),
    ("中国气象局 气象标准", "cma.gov.cn"),
    ("南京博物院 预约参观", "njmuseum.com"),
    ("浙江大学本科招生", "zju.edu.cn"),
    ("中国科学院 院士名单", "cas.cn"),
    ("清华大学图书馆 开放时间", "lib.tsinghua.edu.cn"),
)


RESERVE = (
    ("CSS grid layout MDN", "developer.mozilla.org"),
    ("Kubernetes Pods concepts", "kubernetes.io"),
    ("NOAA Tides and Currents", "noaa.gov"),
    ("IMF data portal", "imf.org"),
    ("International Committee of the Red Cross Geneva Conventions", "icrc.org"),
    ("RISC-V ratified specifications", "riscv.org"),
    ("国家自然科学基金委员会 项目指南", "nsfc.gov.cn"),
    ("中国互联网络信息中心 统计报告", "cnnic.cn"),
    ("中国科学技术大学 本科招生", "ustc.edu.cn"),
    ("上海博物馆 参观预约", "shanghaimuseum.net"),
    ("苏州博物馆 开放时间", "szmuseum.com"),
    ("北京大学 官网", "pku.edu.cn"),
)


def _cases(split):
    if split not in {"dev", "holdout"}:
        raise ValueError("未知的检索组")
    return CASES if split == "dev" else RESERVE


def plan():
    items = list(range(len(CASES)))
    return [[i] for i in items] + [items[i::4] for i in range(4)]


def _ranks(row, indices, cases):
    sources = row["sources"]
    if (
        not isinstance(sources, list)
        or len(sources) > 6
        or type(row["calls"]) is not int
        or not 0 <= row["calls"] <= 12
        or (sources and not row["calls"])
        or type(row["warnings"]) is not int
        or row["warnings"] < 0
        or row["indices"] != indices
        or set(row) != {"indices", "calls", "warnings", "sources"}
    ):
        raise ValueError("查询顺序、上游配额或来源数量有误")
    ranks = [0] * len(indices)
    for rank, item in enumerate(sources, 1):
        host, matches = item["host"], item["matched"]
        if (
            set(item) != {"host", "matched"}
            or not isinstance(host, str)
            or domain(host) != host
            or not isinstance(matches, list)
            or not matches
            or any(type(i) is not int or not 1 <= i <= len(indices) for i in matches)
            or len(set(matches)) != len(matches)
        ):
            raise ValueError("来源域名或子查询编号有误")
        for match in matches:
            pos = match - 1
            target = cases[indices[pos]][1]
            if not ranks[pos] and (host == target or host.endswith("." + target)):
                ranks[pos] = rank
    return ranks


def _summary(groups):
    ranks = [r for group in groups for r in group]
    return {
        "total": len(ranks),
        "first": ranks.count(1),
        "top3": sum(1 <= rank <= 3 for rank in ranks),
        "top6": sum(map(bool, ranks)),
        "complete": sum(all(group) for group in groups),
        "mrr": round(sum(1 / r for r in ranks if r) / len(ranks), 5),
        "ranks": groups,
    }


def score(rows: list[dict], *, split="dev") -> dict:
    cases = _cases(split)
    if not isinstance(rows, list) or len(rows) != len(plan()):
        raise ValueError("缺少独立或组合查询")
    try:
        ranks = [_ranks(r, group, cases) for r, group in zip(rows, plan(), strict=True)]
    except (TypeError, KeyError, AttributeError) as exc:
        raise ValueError("站点检索归档无效") from exc
    return {
        "schema": "general-sites-1" if split == "dev" else "general-sites-holdout-1",
        "suite": hashlib.sha256(json.dumps([cases, plan()]).encode()).hexdigest(),
        "singles": _summary(ranks[: len(CASES)]),
        "groups": _summary(ranks[len(CASES) :]),
        "calls": sum(r["calls"] for r in rows),
        "warnings": sum(bool(r["warnings"]) for r in rows),
        "rows": rows,
    }


def regrade(record: dict):
    if not isinstance(record, dict):
        raise TypeError("无效站点记录")
    split = "holdout" if record.get("schema") == "general-sites-holdout-1" else "dev"
    if score(record.get("rows"), split=split) != record:
        raise ValueError("复判与原始站点记录不一致")
    return record


def _arm(entry: dict):
    result = regrade(entry["score"])
    pairs = entry["pairs"]
    calls = result["calls"]
    if (
        calls not in (24, 48)
        or not isinstance(pairs, list)
        or len(pairs) != calls
        or not re.fullmatch(r"[a-f0-9]{64}", entry["runtime"])
        or not re.fullmatch(r"[a-f0-9]{7,40}", entry["commit"])
        or any(
            not isinstance(pair, list)
            or len(pair) != 2
            or not all(re.fullmatch(r"[a-f0-9]{64}", part) for part in pair)
            for pair in pairs
        )
        or hashlib.sha256(json.dumps(pairs).encode()).hexdigest()
        != entry["response_pairs_sha256"]
    ):
        raise ValueError("站点检索摘要不符")
    half = calls // 2
    ordered = sorted(pairs)
    if (
        ordered[::2] != ordered[1::2]
        or len(dict(pairs)) != half
        or any(
            row["calls"] != len(row["indices"]) * (calls // 24)
            for row in result["rows"]
        )
    ):
        raise ValueError("组合查询与独立查询的上游响应不一致")
    return {
        key: entry[key]
        for key in ("score", "runtime", "commit", "response_pairs_sha256")
    }


def compare(bundle: dict, left: str, right: str):
    """只有同一题集、同一批上游响应才允许比较。摘要用于发现归档误配。"""
    try:
        if bundle["schema"] != "sites-study-1" or left == right:
            raise ValueError("站点检索对照无效")
        items = bundle["comparisons"]
        by_name = {item["name"]: item for item in items}
        if len(items) != len(by_name):
            raise ValueError("站点检索记录重名")
        before, after = (_arm(by_name[name]) for name in (left, right))
        if (
            before["score"]["suite"] != after["score"]["suite"]
            or before["response_pairs_sha256"] != after["response_pairs_sha256"]
        ):
            raise ValueError("站点检索题集或响应不同")
    except (TypeError, KeyError, AttributeError) as exc:
        raise ValueError("无效站点对照记录") from exc
    return {"before": before, "after": after}


async def run(client, *, split="dev"):
    cases = _cases(split)
    rows = []
    for group in plan():
        response = await client.post(
            "/v1/search", json={"queries": [cases[i][0] for i in group], "limit": 6}
        )
        payload = response.raise_for_status().json()
        sources = []
        for item in payload["sources"]:
            url = urlsplit(item["url"])
            if url.scheme not in {"http", "https"} or url.hostname != item["host"]:
                raise ValueError("来源与实际地址不一致")
            sources.append({"host": item["host"], "matched": item["matched"]})
        rows.append(
            {
                "indices": group,
                "calls": payload["calls"],
                "warnings": len(payload["warnings"]),
                "sources": sources,
            }
        )
    return score(rows, split=split)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=endpoint, default="http://127.0.0.1:8080")
    parser.add_argument("--split", choices=["dev", "holdout"], default="dev")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path)
    mode.add_argument("--regrade", type=Path)
    args = parser.parse_args()

    async def invoke():
        token = os.environ.get("MEW_WEB_USER_TOKEN")
        if not token:
            parser.error("未设置 MEW_WEB_USER_TOKEN")
        if args.output.exists():
            parser.error("输出文件必须是新文件")
        async with httpx.AsyncClient(
            base_url=args.base,
            headers={"Authorization": "Bearer " + token},
            trust_env=False,
            follow_redirects=False,
            timeout=150,
        ) as client:
            return await run(client, split=args.split)

    if args.regrade:
        result = regrade(json.loads(args.regrade.read_text("utf8")))
    else:
        result = asyncio.run(invoke())
        with args.output.open("x", encoding="utf8") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
    print(json.dumps({k: v for k, v in result.items() if k != "rows"}))


if __name__ == "__main__":
    main()
