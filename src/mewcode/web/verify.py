"""对部署好的后端做有限次在线验收，不读取本地对话、凭据文件或用户图片。"""

from __future__ import annotations

import argparse
import base64
import io
import os
import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

import httpx
from PIL import Image


@dataclass(frozen=True)
class Case:
    question: str
    topic: str
    expected: str
    subject: str


# 不把目标域名送入检索请求。该集合用于观察接入后的排名变化。
SITES = (
    ("Python asyncio TaskGroup documentation", "docs.python.org"),
    ("国家博物馆 开放时间", "chnmuseum.cn"),
    ("NASA Artemis II mission NASA", "nasa.gov"),
    ("北京故宫博物院 开放时间", "dpm.org.cn"),
    ("Django QuerySet API reference", "docs.djangoproject.com"),
    ("上海图书馆 官网", "library.sh.cn"),
    ("PostgreSQL JSON functions documentation", "postgresql.org"),
    ("European Space Agency ESA Hera mission", "esa.int"),
)


# 检索诊断只发送关键词，标题与判据都留在调用端。只计预设词条内的命中。
PASSAGES = (
    ("Apollo 11 quarantine lifted", ("Apollo 11",), r"August 10, 1969"),
    ("Voyager 1 launch rocket", ("Voyager 1",), r"Titan IIIE"),
    (
        "Eiffel Tower paint maintenance",
        ("Eiffel Tower",),
        r"(?:every 7 years|every seven years)",
    ),
    ("Panama Canal reservoir above sea level", ("Panama Canal",), r"(?:85 feet|26 m)"),
    ("Mount Everest British expedition 1953 leader", ("Mount Everest",), r"John Hunt"),
    ("Great Wall of China Ming length", ("Great Wall of China",), r"8,850"),
    ("故宫博物院成立于哪一年", ("故宫博物院", "故宮博物院"), r"1925"),
    ("上海中心大厦有多高", ("上海中心大厦", "上海中心大廈"), r"632"),
)


def passage_rank(
    report: dict, titles: tuple[str, ...], pattern: str
) -> tuple[int, bool]:
    for index, source in enumerate(report["sources"][:8], 1):
        target = urlsplit(source["url"])
        if (
            target.scheme == "https"
            and target.netloc in {"en.wikipedia.org", "zh.wikipedia.org"}
            and target.netloc == source["host"]
            and source["title"] in titles
            and unquote(target.path).replace("_", " ") == "/wiki/" + source["title"]
        ):
            return index, bool(re.search(pattern, source["excerpt"], re.IGNORECASE))
    return 0, False


QUESTIONS = (
    Case("FastAPI 是用什么语言开发的？", "code", "Python", "FastAPI"),
    Case(
        "What programming language is FastAPI written in?", "code", "Python", "FastAPI"
    ),
    Case("紫禁城始建于哪一年？", "general", "1406", "故宫|故宮|紫禁城"),
)


def supported(case: Case, data: dict) -> bool:
    """答案和实际引用的同一份证据都须命中预期文字，不把命中率解释成通用准确率。"""
    answer = data.get("answer", "")
    expected = case.expected.casefold()
    if expected not in answer.casefold():
        return False
    for src in data.get("citations", []):
        if case.topic == "code" and src.get("host") == "github.com":
            parts = urlsplit(src.get("url", "")).path.strip("/").split("/")
            if len(parts) < 2 or not re.fullmatch(
                case.subject, parts[1], re.IGNORECASE
            ):
                continue
        text = f"{src['title']} {src['excerpt']}"
        if (
            f"[{src['id']}]" in answer.upper()
            and re.search(case.subject, text, re.IGNORECASE)
            and expected in text.casefold()
        ):
            return True
    return False


def endpoint(value: str) -> str:
    url = urlsplit(value)
    local = url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}
    if (
        not url.hostname
        or url.query
        or url.fragment
        or url.username is not None
        or (url.scheme != "https" and not local)
    ):
        raise ValueError("验收地址须使用 HTTPS 或本机 HTTP，且不能包含账号或查询参数")
    return value.rstrip("/")


def site_rank(report: dict, target: str) -> int:
    for index, source in enumerate(report["sources"][:6], 1):
        host = urlsplit(source["url"]).hostname
        if (
            host
            and host == source["host"]
            and (host == target or host.endswith("." + target))
        ):
            return index
    return 0


def check(
    client: httpx.Client,
    *,
    questions=False,
    vision=False,
    sites=False,
    charts=False,
    passages=False,
) -> bool:
    def post(path, data):
        response = client.post(path, json=data)
        response.raise_for_status()
        return response.json()

    client.get("/healthz").raise_for_status()
    caps = client.get("/v1/capabilities").raise_for_status().json()
    print("服务声明的检索源", caps["sources"])
    report = post(
        "/v1/search",
        {
            "queries": ["FastAPI"],
            "topic": "code",
            "depth": "deep",
            "limit": 3,
        },
    )
    hosts = [src["host"] for src in report["sources"]]
    ok = (
        bool(hosts)
        and report["calls"] <= 12
        and any("fastapi" in s["title"].casefold() for s in report["sources"])
    )
    print("检索", "通过" if ok else "待核查", hosts, report["warnings"])
    if sites:
        ranks = []
        for query, target in SITES:
            batch = post("/v1/search", {"queries": [query], "limit": 6})
            rank = site_rank(batch, target)
            print(
                query,
                target,
                "第" + str(rank) + "位" if rank else "未命中",
                batch["warnings"],
            )
            ranks.append(rank)
            ok = ok and batch["calls"] <= 12
        total = len(ranks)
        top_three = sum(0 < rank <= 3 for rank in ranks)
        mrr = sum(1 / rank for rank in ranks if rank) / total
        print(
            f"目标域名首位 {ranks.count(1)}/{total}，前三 {top_three}/{total}，MRR@6 {mrr:.3f}"
        )
        ok = ok and top_three == total
    if passages:
        found = matched = count = 0
        for query, titles, pattern in PASSAGES:
            report = post(
                "/v1/search",
                {
                    "queries": [query],
                    "domains": ["wikipedia.org"],
                    "depth": "deep",
                    "limit": 8,
                },
            )
            rank, hit = passage_rank(report, titles, pattern)
            found += bool(rank)
            matched += hit
            count += report["calls"]
            ok = ok and report["calls"] <= 12
            print(query, "命中" if hit else "缺少预设证据", report["warnings"])
        total = len(PASSAGES)
        print(f"预设词条 {found}/{total}，事实命中 {matched}/{total}，上游请求 {count}")
        ok = ok and matched == total
    if questions:
        matched = 0
        for case in QUESTIONS:
            data = post(
                "/v1/chat",
                {
                    "message": case.question,
                    "temporary": True,
                    "search": "required",
                    "search_options": {
                        "topic": case.topic,
                        "depth": "deep",
                        "limit": 3,
                    },
                },
            )
            result = supported(case, data) and not data["conversation_id"]
            matched += int(result)
            print(
                case.question,
                "通过" if result else "待核查",
                [s["host"] for s in data["citations"]],
                data["warnings"],
            )
        print(f"公开题答案与引用同时命中 {matched}/{len(QUESTIONS)}")
        ok = ok and matched == len(QUESTIONS)
    if vision:
        buffer = io.BytesIO()
        Image.new("RGB", (128, 128), "blue").save(buffer, "PNG")
        image = base64.b64encode(buffer.getvalue()).decode("ascii")
        data = post(
            "/v1/chat",
            {
                "message": "What color is this image? Reply with one word.",
                "temporary": True,
                "search": "off",
                "images": ["data:image/png;base64," + image],
            },
        )
        recognized = (
            bool(
                re.fullmatch(
                    r"(?:blue|蓝色?)[.。!！]?", data["answer"].strip(), re.IGNORECASE
                )
            )
            and not data["conversation_id"]
        )
        print("蓝色样本识别", "通过" if recognized else "待核查")
        ok = ok and recognized
    if charts:
        from .vision_checks import visual_cases

        for case in visual_cases():
            passed = case.passed(post("/v1/chat", case.request()))
            print(case.label, "通过" if passed else "待核查")
            ok = ok and passed
    return ok


def main():
    parser = argparse.ArgumentParser(
        description="服务线上检查，需指定 MEW_WEB_USER_TOKEN，可能产生检索与模型费用"
    )
    parser.add_argument("--base", type=endpoint, default="http://127.0.0.1:8080")
    parser.add_argument(
        "--questions", action="store_true", help="发送三条公开问题，检查答案与实际引用"
    )
    parser.add_argument(
        "--vision", action="store_true", help="提交一张程序生成的蓝色小图"
    )
    parser.add_argument(
        "--charts", action="store_true", help="追加三道图形计数、图表读数与双图比较题"
    )
    parser.add_argument(
        "--sites", action="store_true", help="追加 8 条通用网页检索，统计目标域名排名"
    )
    parser.add_argument(
        "--passages",
        action="store_true",
        help="发送八个公开检索词，检查指定百科词条内是否含有目标事实",
    )
    args = parser.parse_args()
    token = os.environ.get("MEW_WEB_USER_TOKEN")
    if not token:
        parser.error("请给验收进程设置当前用户的 MEW_WEB_USER_TOKEN")
    try:
        with httpx.Client(
            base_url=args.base,
            headers={"Authorization": "Bearer " + token},
            timeout=150,
            follow_redirects=False,
        ) as client:
            ok = check(
                client,
                questions=args.questions,
                vision=args.vision,
                sites=args.sites,
                charts=args.charts,
                passages=args.passages,
            )
    except httpx.HTTPStatusError as error:
        parser.exit(1, f"验收请求失败，HTTP {error.response.status_code}\n")
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        parser.exit(1, "无法连接服务或接口响应格式不符\n")
    if not ok:
        parser.exit(1, "部分检查未通过，请核对模型、检索覆盖和上游连接\n")


if __name__ == "__main__":
    main()
