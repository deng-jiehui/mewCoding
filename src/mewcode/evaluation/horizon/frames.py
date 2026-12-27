"""用指定模型和英文维基百科运行固定 FRAMES 子集，参考信息只交给评分端。"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import io
import json
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

import httpx

from mewcode.config import Config, load_config
from mewcode.errors import ConfigError

from .accounting import duration
from .freeze import runtime_digest
from .gateway import option, validate_model, verify_journal
from .research_trial import OUTPUT_LIMIT, Bridge, model_options
from .runner import save
from .suite import encode

REVISION = "01448f9500f3a1d19d442c74b5c0f18b63bc7abc"
DIGEST = "5a793c82a5fd400ffbed7cc1ccd25f5d2214246d8bf6d63a6c8eb82e4b73e92e"
SPLITS = {
    "dev": (493, 818, 672, 569),
    "holdout": (167, 670, 709, 693),
    "blind": (320, 488, 568, 814),
}
INSTRUCTION = (
    "\nGive only the short final answer and inline citations [S1] [S2] "
    "using the actual source IDs for the relevant Wikipedia articles. "
    "If you cannot verify the answer, say so."
)
CITE = re.compile(r"\[(S\d+)\]", re.IGNORECASE)
_WIKI = "en.wikipedia.org"


@dataclass(frozen=True)
class Question:
    number: int
    prompt: str
    answer: str
    links: tuple[str, str]


def article(url: str) -> str:
    # 保留标题大小写，拒绝非词条页面、端口和伪装成主机名的链接。
    loc = urlsplit(url)
    if (
        loc.scheme != "https"
        or loc.netloc != _WIKI
        or not loc.path.startswith("/wiki/")
    ):
        raise ValueError("非英文维基词条")
    name = unquote(loc.path[6:]).replace(" ", "_")
    if not name or name.startswith("/") or ".." in name.split("/"):
        raise ValueError("无效的词条名")
    return name


def blind_order(rows):
    """独立追加抽样，先排除已用题目，再按格式筛选并用固定种子排序。"""
    numbers = []
    excluded = set(SPLITS["dev"] + SPLITS["holdout"])
    for row in rows:
        index = int(row[""])
        answer, prompt = row["Answer"].strip(), row["Prompt"].strip()
        urls = [row["wikipedia_link_1"], row["wikipedia_link_2"]]
        if (
            index in excluded
            or row["wikipedia_link_3"]
            or any(not u or "#" in u or "?" in u for u in urls)
            or not 60 <= len(prompt) <= 275
            or answer.casefold() in prompt.casefold()
            or len(answer) < 5
            or not re.fullmatch(
                r"[A-Z][A-Za-z'-]*(?: [a-zA-Z][a-zA-Z'-]*){0,3}", answer
            )
            or re.search(
                r"^(no|none|unknown|yes|unverified|not|cannot|both|neither|nothing)\b",
                answer,
                flags=re.IGNORECASE,
            )
        ):
            continue
        try:
            if len(set(map(article, urls))) == 2:
                numbers.append(index)
        except ValueError:
            continue
    return sorted(
        numbers,
        key=lambda n: hashlib.sha256(f"mew-frames-blind-1|{n}".encode()).digest(),
    )


def select(path: Path, split: str) -> list[Question]:
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != DIGEST:
        raise ValueError("需要指定版本的 FRAMES test.tsv")
    rows = csv.DictReader(
        io.StringIO(raw.decode("utf-8-sig"), newline=""), delimiter="\t"
    )
    if split == "blind":
        rows = list(rows)
        if tuple(blind_order(rows)[:4]) != SPLITS[split]:
            raise ValueError("新增盲测的抽样顺序错误")
    selected = {int(r[""]): r for r in rows if int(r[""]) in SPLITS[split]}
    cases = []
    for index in SPLITS[split]:
        row = selected[index]
        links = (row["wikipedia_link_1"], row["wikipedia_link_2"])
        if len(set(map(article, links))) != 2 or row["wikipedia_link_3"]:
            raise ValueError("题目参考来源数量错误")
        cases.append(Question(index, row["Prompt"], row["Answer"].strip(), links))
    return cases


def _plain(value: str) -> str:
    return " ".join(CITE.sub("", value).strip(" \r\n\t.。*_").casefold().split())


def _score(case: Question, row: dict) -> dict:
    calls, statuses = row["calls"], row["web"]
    received, cited = row["sources"], row["citations"]
    used = {m.upper() for m in CITE.findall(row["answer"])}
    if (
        row["id"] != case.number
        or type(row["id"]) is not int
        or not 1 <= len(calls) <= 4
        or (received and 200 not in statuses)
        or len(statuses) > 12
        or any(type(n) is not int or (n != 0 and not 100 <= n <= 599) for n in statuses)
        or any(not re.fullmatch(r"S[1-9]\d*", key) for key in received)
        or used != set(cited)
        or any(received.get(key) != url for key, url in cited.items())
        or row["status"] != 200
    ):
        raise ValueError("题目、预算、引用或服务状态不一致")
    duration(row["elapsed"])
    refs = set(map(article, case.links))
    visible = refs & {article(url) for url in received.values()}
    supported = refs & {article(url) for url in cited.values()}
    exact = _plain(case.answer) == _plain(row["answer"])
    unavailable = (
        not received and bool(statuses) and not any(n == 200 for n in statuses)
    )
    return {
        "id": case.number,
        "exact": exact,
        "retrieved": len(visible),
        "cited": len(supported),
        "unavailable": unavailable,
        "passed": exact and supported == refs,
        "requests": len(calls),
        "web_calls": len(statuses),
    }


def summarize(cases, rows) -> dict:
    calls = [n for row in rows for n in row["calls"]]
    if any(type(n) is not int for n in calls) or calls != list(
        range(1, len(calls) + 1)
    ):
        raise ValueError("模型请求编号不连续")
    results = [_score(q, r) for q, r in zip(cases, rows, strict=True)]
    return {
        "total": len(cases),
        "references": sum(len(q.links) for q in cases),
        "cases": results,
        **{
            k: sum(r[k] for r in results)
            for k in (
                "exact",
                "retrieved",
                "cited",
                "unavailable",
                "passed",
                "requests",
                "web_calls",
            )
        },
    }


def _attempt(response: httpx.Response) -> dict:
    """只保留中断诊断所需的状态和计数，不存模型草稿、思考文本或上游错误正文。"""
    result = {"http": response.status_code}
    if response.status_code != 200:
        return result
    try:
        data = response.json()
        choice = data["choices"][0]
        finish = choice.get("finish_reason")
        if finish in ("length", "stop", "tool_calls", "content_filter"):
            result["finish"] = finish
        msg = choice["message"]
        result["reasoning_only"] = bool(
            msg.get("reasoning_content")
            and not any(
                msg.get(k)
                for k in ("content", "tool_calls", "function_call", "refusal")
            )
        )
        tokens = data.get("usage", {}).get("completion_tokens")
        if type(tokens) is int and tokens >= 0:
            result["tokens"] = tokens
    except (
        ValueError,
        TypeError,
        AttributeError,
        IndexError,
        KeyError,
        RecursionError,
    ):
        result["invalid_response"] = True
    return result


class Live(Bridge):
    """模型默认回环，检索只允许英文百科搜索与词条提取。分别统计两类调用。"""

    def __init__(self, cfg, http, limit, wiki, *, allow_remote=False, journal=None):
        super().__init__(cfg, http, limit, allow_remote=allow_remote, journal=journal)
        self.wiki = wiki

    def reset(self):
        super().reset()
        self.web = []
        self.attempts = []

    async def __call__(self, req):
        if str(req.url) == "https://model.example/v1/chat/completions":
            try:
                response = await super().__call__(req)
            except httpx.HTTPError:
                self.attempts.append({"transport_error": True})
                raise
            self.attempts.append(_attempt(response))
            return response
        if (
            req.method != "GET"
            or req.url.scheme != "https"
            or urlsplit(str(req.url)).netloc != _WIKI
            or req.url.path not in {"/w/rest.php/v1/search/page", "/w/api.php"}
            or len(self.web) >= 12
        ):
            raise ValueError("非预期检索或超出公开检索预算")
        index = len(self.web)
        self.web.append(0)
        response = await self.wiki.get(
            str(req.url),
            headers={"User-Agent": req.headers["user-agent"]},
            follow_redirects=False,
        )
        self.web[index] = response.status_code
        return response


def _meta(model, split, limit, *, endpoint="local"):
    if endpoint not in {"local", "remote"}:
        raise ValueError("未知模型端点类型")
    return {
        "schema": "frames-direct-remote-1"
        if endpoint == "remote"
        else "frames-direct-1",
        "model": model,
        "split": split,
        "data_sha256": DIGEST,
        "endpoint_type": endpoint,
        "temperature": 0,
        "max_tokens": OUTPUT_LIMIT,
        "max_calls": limit,
        "ids": list(SPLITS[split]),
        "prompt_sha256": hashlib.sha256(INSTRUCTION.encode()).hexdigest(),
    }


async def run(cfg: Config, split, data, out, http, wiki, limit, *, allow_remote=False):
    from mewcode.web.api import Settings, create_app

    cases = select(data, split)
    kind = validate_model(cfg, allow_remote=allow_remote)
    if limit != len(cases) * 4:
        raise ValueError("每题固定四次请求预算")
    out.mkdir(parents=True, exist_ok=False)
    save(
        out / "manifest.json",
        {
            **_meta(cfg.model, split, limit, endpoint=kind),
            "runtime_sha256": runtime_digest(),
        },
    )
    key = secrets.token_urlsafe(32)
    bridge = Live(
        cfg,
        http,
        limit,
        wiki,
        allow_remote=allow_remote,
        journal=out / "model-calls.json" if kind == "remote" else None,
    )
    rows = []
    with TemporaryDirectory(prefix="mew-wiki-") as tmp:
        settings = Settings(
            database_url=f"sqlite:///{Path(tmp) / 'test.db'}",
            credentials=[{"tenant": "public", "user": "test", "token": key}],
            model_url="https://model.example/v1",
            text_model=cfg.model,
            **model_options(Settings, cfg),
            public_search=True,
        )
        app = create_app(settings, transport=httpx.MockTransport(bridge))
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://local.test",
                headers={"Authorization": "Bearer " + key},
            ) as client,
        ):
            for case in cases:
                bridge.reset()
                start = time.monotonic()
                reply = await client.post(
                    "/v1/chat",
                    json={
                        "message": case.prompt + INSTRUCTION,
                        "search": "required",
                        "temporary": True,
                        "search_options": {
                            "domains": [_WIKI],
                            "topic": "general",
                            "limit": 8,
                            "depth": "deep",
                        },
                    },
                )
                if reply.status_code != 200:
                    save(
                        out / "interrupted.json",
                        {
                            "id": case.number,
                            "status": reply.status_code,
                            "requests": bridge.count,
                            "model_attempts": bridge.attempts,
                            "web_status": bridge.web,
                        },
                    )
                    raise ValueError("模型或服务未完成，不能配对")
                answer = reply.json()
                rows.append(
                    {
                        "id": case.number,
                        "status": reply.status_code,
                        "answer": answer["answer"],
                        "sources": bridge.sources,
                        "citations": {s["id"]: s["url"] for s in answer["citations"]},
                        "calls": bridge.calls,
                        "web": bridge.web,
                        "elapsed": round(time.monotonic() - start, 2),
                    }
                )
                save(out / "turns.json", rows)
                if not bridge.calls:
                    # 接口可以正常返回检索故障。没有模型作答时无法按原协议计分，
                    # 保留已观测的请求并立即停批，不再消耗其余题目的请求额度。
                    failed = bridge.web and 200 not in bridge.web
                    save(
                        out / "interrupted.json",
                        {
                            "id": case.number,
                            "status": reply.status_code,
                            "requests": bridge.count,
                            "model_attempts": bridge.attempts,
                            "web_status": bridge.web,
                            "web_calls": len(bridge.web),
                            "reason": "unavailable" if failed else "no_model",
                        },
                    )
                    raise ValueError("未产生模型请求，评测中断，不能配对")
    result = summarize(cases, rows)
    save(out / "results.json", result)
    return result


def replay(folder, data):
    def read(filename):
        path = (folder / filename).resolve(strict=True)
        if path.parent != folder.resolve(strict=True):
            raise ValueError("归档越界")
        return json.loads(path.read_text("utf-8"))

    info = read("manifest.json")
    cases = select(data, info["split"])
    expected = _meta(
        info["model"], info["split"], len(cases) * 4, endpoint=info["endpoint_type"]
    )
    result = summarize(cases, read("turns.json"))
    if info["endpoint_type"] == "remote":
        verify_journal(read("model-calls.json"), result["requests"])
    if (
        not re.fullmatch("[a-f0-9]{64}", info["runtime_sha256"])
        or any(info[k] != v for k, v in expected.items())
        or result != read("results.json")
    ):
        raise ValueError("数据、预算或得分不一致")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument("--split", choices=tuple(SPLITS), default="dev")
    parser.add_argument("--regrade", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--max-calls", type=int)
    option(parser)
    args = parser.parse_args()

    async def evaluate():
        if args.regrade:
            return replay(args.regrade, args.data)
        if not (args.output and args.config and args.max_calls):
            parser.error("需要模型配置、全新归档和请求上限")
        async with (
            httpx.AsyncClient(trust_env=False, timeout=120) as http,
            httpx.AsyncClient(timeout=12) as wiki,
        ):
            return await run(
                load_config(args.config),
                args.split,
                args.data,
                args.output,
                http,
                wiki,
                args.max_calls,
                allow_remote=args.allow_remote,
            )

    try:
        result = asyncio.run(evaluate())
    except (ConfigError, OSError, KeyError, ValueError, TypeError, httpx.HTTPError):
        parser.error("请核实模型、数据、预算或档案")
    print(encode(result))
    return 0 if result["passed"] == result["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
