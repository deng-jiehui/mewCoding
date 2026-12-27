"""检索追问的端到端评测。默认本机模型，检索使用固定的虚构文档。"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import secrets
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from mewcode.config import Config, load_config
from mewcode.errors import ConfigError

from . import research_suite as suite
from .freeze import runtime_digest
from .gateway import UsageJournal, option, validate_model, verify_journal
from .runner import save
from .suite import encode

OUTPUT_LIMIT = 300
_TURNS = sum(len(steps) for steps in suite.DIALOGS.values())


def validate(cfg: Config, limit: int, *, allow_remote: bool = False) -> None:
    validate_model(cfg, allow_remote=allow_remote)
    if limit < 4 * _TURNS:
        raise ValueError("请明确提供可覆盖每轮至多四次调用的总预算")


def fingerprint() -> str:
    digest = hashlib.sha256()
    for path in (Path(suite.__file__), Path(__file__)):
        digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()


def model_options(settings_type, cfg: Config) -> dict:
    # 模型经进程内转发，能力识别仍使用实际端点。旧版运行时保持原请求。
    if "direct_retry" not in settings_type.model_fields:
        return {}
    from mewcode.web.assistant import local_direct_retry

    options = {"direct_retry": local_direct_retry(cfg.base_url, cfg.model)}
    if "max_output_tokens" in settings_type.model_fields:
        # 让后端规划时看见转发器实际执行的硬上限，转发器仍独立强制执行原额度。
        options["max_output_tokens"] = OUTPUT_LIMIT
    return options


class Bridge:
    """只将对话请求转发到指定模型端点，检索索引留在进程内。"""

    def __init__(self, cfg, http, limit, *, allow_remote=False, journal=None):
        if validate_model(cfg, allow_remote=allow_remote) == "remote" and not journal:
            raise ValueError("远程批次缺少请求账目路径")
        self.usage = UsageJournal(journal)
        self.config, self.model, self.limit = cfg, http, limit
        self.count = 0
        self.reset()

    def reset(self):
        self.queries = []
        self.sources = {}
        self.calls = []

    def observe(self, body):
        for item in body["messages"]:
            if item["role"] not in {"tool", "user"}:
                continue
            try:
                report = json.loads(item["content"].splitlines()[-1])
            except (ValueError, IndexError):
                continue
            if isinstance(report, dict):
                for row in report.get("sources", []):
                    self.sources[row["id"]] = row["url"]

    async def __call__(self, req):
        if req.url.host == "index.example" and req.url.path == "/search":
            query = req.url.params["q"]
            self.queries.append(query)
            hits = [
                {"url": p.url, "title": p.title, "content": p.text}
                for p in suite.search(query)
            ]
            return httpx.Response(200, json={"results": hits})
        if str(req.url) != "https://model.example/v1/chat/completions":
            raise ValueError("意外的外部请求")
        if self.count >= self.limit or len(self.calls) >= 4:
            raise ValueError("模型请求数超出预算")
        body = json.loads(req.content)
        self.observe(body)
        body.update(temperature=0, max_tokens=OUTPUT_LIMIT)
        self.count += 1
        self.calls.append(self.count)
        return await self.usage.send(self.count, self.model, self.config, body)


def _review(name, index, step, row):
    if row["dialog"] != name or row["turn"] != index:
        raise ValueError("会话次序或题目不一致")
    candidates = {p.url for q in row["queries"] for p in suite.search(q)}
    seen = set(row["sources"].values())
    if (
        not seen <= candidates
        or not 1 <= len(row["calls"]) <= 4
        or not 1 <= len(row["queries"]) <= 12
        or any(row["sources"].get(c["id"]) != c["url"] for c in row["citations"])
    ):
        raise ValueError("引用、检索或请求数量与实际可见内容不一致")
    metrics = suite.score(step, row["answer"], row["citations"])
    targets = {suite.PAGES[key].url for key, _ in step.facts}
    if not targets:
        # 不允许未查到对象就靠通用兜底获得拒答分。
        subject = "朔湾馆" if name == "festival" else "micastream"
        checked = any(subject in q.casefold() for q in row["queries"]) and bool(seen)
        metrics["passed"] &= checked
    return {
        **metrics,
        "retrieved": len(targets & seen),
        "dialog": name,
        "turn": index,
    }


def summarize(rows):
    checks = [
        _review(name, i, step, row)
        for (name, i, step), row in zip(
            (
                (name, i, step)
                for name, turns in suite.DIALOGS.items()
                for i, step in enumerate(turns, 1)
            ),
            rows,
            strict=True,
        )
    ]
    calls = [n for row in rows for n in row["calls"]]
    if any(type(n) is not int for n in calls) or calls != list(
        range(1, len(calls) + 1)
    ):
        raise ValueError("请求序号不连续")
    return {
        "turns": len(checks),
        "dialogs": len(suite.DIALOGS),
        "complete": sum(
            all(c["passed"] for c in checks if c["dialog"] == name)
            for name in suite.DIALOGS
        ),
        "followups": sum(c["turn"] > 1 and c["passed"] for c in checks),
        "unanswered_correct": sum(not c["facts"] and c["passed"] for c in checks),
        "requests": len(calls),
        "queries": sum(len(row["queries"]) for row in rows),
        "isolated": sum(
            row.get("isolated") is True
            for row in rows
            if row["turn"] == len(suite.DIALOGS[row["dialog"]])
        ),
        **{
            key: sum(c[key] for c in checks)
            for key in ("passed", "supported", "retrieved", "facts")
        },
        "checks": checks,
    }


async def _session(client, bridge, out, keys):
    rows = []
    for name, turns in suite.DIALOGS.items():
        conversation = None
        for i, step in enumerate(turns, 1):
            bridge.reset()
            start = time.monotonic()
            reply = await client.post(
                "/v1/chat",
                json={
                    "message": step.question,
                    "conversation_id": conversation,
                    "search": "required",
                },
            )
            if reply.status_code != 200:
                save(
                    out / "interrupted.json",
                    {
                        "dialog": name,
                        "turn": i,
                        "requests": bridge.count,
                        "status": reply.status_code,
                    },
                )
                raise ValueError(
                    f"{name} 第 {i} 轮服务未完成，HTTP {reply.status_code}，不计分"
                )
            data = reply.json()
            if conversation and data["conversation_id"] != conversation:
                raise ValueError("未保持原会话")
            conversation = data["conversation_id"]
            row = {
                "dialog": name,
                "turn": i,
                "queries": bridge.queries,
                "sources": bridge.sources,
                "calls": bridge.calls,
                "elapsed": round(time.monotonic() - start, 2),
                "citations": [
                    {"id": s["id"], "url": s["url"]} for s in data["citations"]
                ],
                "answer": data["answer"],
                "warnings": data["warnings"],
            }
            if i == len(turns):
                path = f"/v1/conversations/{conversation}"
                own = await client.get(path)
                other = await client.get(
                    path, headers={"Authorization": "Bearer " + keys[1]}
                )
                row["isolated"] = (
                    own.status_code == 200
                    and len(own.json()) == len(turns)
                    and other.status_code == 404
                )
            rows.append(row)
            save(out / "turns.json", rows)
            print(
                name,
                i,
                "requests",
                len(bridge.calls),
                "queries",
                len(bridge.queries),
                flush=True,
            )
    return rows


async def run(cfg, out, http, limit, *, allow_remote=False):
    from mewcode.web.api import Settings, create_app

    validate(cfg, limit, allow_remote=allow_remote)
    kind = validate_model(cfg, allow_remote=allow_remote)
    out.mkdir(parents=True, exist_ok=False)
    bridge = Bridge(
        cfg,
        http,
        limit,
        allow_remote=allow_remote,
        journal=out / "model-calls.json" if kind == "remote" else None,
    )
    save(
        out / "manifest.json",
        {
            "schema": "web-dialogs-remote-1" if kind == "remote" else "web-dialogs-1",
            "model": cfg.model,
            "max_calls": limit,
            "runtime_sha256": runtime_digest(),
            "suite_sha256": fingerprint(),
            "max_tokens": OUTPUT_LIMIT,
            "temperature": 0,
            "endpoint_type": kind,
        },
    )
    keys = [secrets.token_urlsafe(32) for _ in range(2)]
    with TemporaryDirectory(prefix="mew-research-") as tmp:
        settings = Settings(
            database_url=f"sqlite:///{Path(tmp) / 'test.db'}",
            credentials=[
                {"tenant": tenant, "user": "demo", "token": key}
                for tenant, key in zip(("north", "south"), keys, strict=True)
            ],
            model_url="https://model.example/v1",
            text_model=cfg.model,
            **model_options(Settings, cfg),
            searxng="https://index.example",
        )
        app = create_app(settings, transport=httpx.MockTransport(bridge))
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://local.test",
                headers={"Authorization": "Bearer " + keys[0]},
            ) as client,
        ):
            rows = await _session(client, bridge, out, keys)
    result = summarize(rows)
    save(out / "results.json", result)
    return result


def replay(folder):
    def read(name):
        path = (folder / name).resolve(strict=True)
        if not path.is_relative_to(folder.resolve(strict=True)):
            raise ValueError("评测文件越界")
        return json.loads(path.read_text("utf8"))

    meta = read("manifest.json")
    report = summarize(read("turns.json"))
    digests = {fingerprint()}
    if meta["endpoint_type"] == "remote":
        expected = "web-dialogs-remote-1"
        verify_journal(read("model-calls.json"), report["requests"])
    elif meta["endpoint_type"] == "local":
        expected = "web-dialogs-1"
        # 旧版仅回环，使用相同的题库、判分与每轮上限。
        digests.add("94e63ac9ac0a5e563f6aa9577d26670c6a2371efc17cb6dca55812b728f37b0e")
    else:
        raise ValueError("未知模型端点类型")
    if (
        meta["schema"] != expected
        or meta["suite_sha256"] not in digests
        or meta["temperature"] != 0
        or meta["max_tokens"] != OUTPUT_LIMIT
        or meta["max_calls"] < 4 * _TURNS
        or report["requests"] > meta["max_calls"]
        or report != read("results.json")
    ):
        raise ValueError("归档条件或复判结果与记录不符")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--regrade", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--max-calls", type=int)
    option(parser)
    args = parser.parse_args()

    async def evaluate():
        if args.regrade:
            return replay(args.regrade)
        if not (args.config and args.output and args.max_calls):
            parser.error("必须指定模型配置、总预算和全新输出目录")
        async with httpx.AsyncClient(trust_env=False, timeout=65) as http:
            return await run(
                load_config(args.config),
                args.output,
                http,
                args.max_calls,
                allow_remote=args.allow_remote,
            )

    try:
        report = asyncio.run(evaluate())
    except (OSError, ConfigError, TypeError, KeyError, ValueError, httpx.HTTPError):
        parser.error("检查模型配置、预算或归档完整性，本次未完成评测")
    print(encode(report))
    return 0 if report["complete"] == report["isolated"] == report["dialogs"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
