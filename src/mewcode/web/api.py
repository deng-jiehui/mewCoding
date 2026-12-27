"""通用助手的 FastAPI 入口。浏览器只持有自己的访问令牌。"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx
import uvicorn
from fastapi import Depends, FastAPI, Request, Response
from fastapi import Query as Param
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from sqlalchemy.exc import SQLAlchemyError

from mewcode.config import load_config
from mewcode.errors import ConfigError
from mewcode.evolution.preferences import preference_choices

from .assistant import Answer, Assistant, Chat, Model, UpstreamError
from .feeds import Feeds
from .identity import AccessTokens, AccountID
from .reader import Reader, validate_pages
from .research import Evidence, Query, Report, Research
from .sources import Sources
from .store import Owner, ServiceError, Store

_MAX_BODY = 9_000_000


class ChatResponse(Answer):
    conversation_id: UUID | None
    request_id: UUID


class DiagnosticResponse(ChatResponse):
    """临时问答的检索输入，仅供客户端核对，不纳入聊天记录。"""

    model_evidence: list[Evidence]


class PreferencePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: Literal["general", "vision", "search", "review", "test"]
    changes: dict[str, str | None] = Field(min_length=1, max_length=16)


class Credential(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    token: SecretStr = Field(min_length=32, max_length=256)
    tenant: AccountID
    user: AccountID


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    database_url: str = Field(repr=False)
    credentials: list[Credential] = Field(default_factory=list, repr=False)
    jwt: AccessTokens | None = Field(default=None, repr=False)
    model_url: str = "https://api.openai.com/v1"
    text_model: str = ""
    vision_model: str = ""
    api_key: str = Field(default="", repr=False)
    tavily: str = Field(default="", repr=False)
    brave: str = Field(default="", repr=False)
    deepseek: str = Field(default="", repr=False)
    searxng: str = ""
    public_search: bool = False
    reader_pages: tuple[str, ...] = Field(default=(), max_length=512, repr=False)
    news_feeds: tuple[str, ...] = Field(default=(), max_length=4, repr=False)
    tool_calling: bool = True
    direct_retry: bool | None = None
    max_output_tokens: int = Field(default=3072, ge=64, le=3072)
    origins: list[str] = Field(default_factory=list)
    rpm: int = Field(default=30, ge=1, le=10000)
    concurrency: int = Field(default=4, ge=1, le=128)

    @model_validator(mode="after")
    def validate_server(self):
        if bool(self.credentials) == bool(self.jwt):
            raise ValueError("请在静态访问令牌与 JWT 验证中选用一种")
        tokens = [c.token.get_secret_value() for c in self.credentials]
        if len(set(tokens)) != len(tokens) or any(
            not (t.isascii() and t.isprintable()) or " " in t for t in tokens
        ):
            raise ValueError("访问令牌必须唯一且不含空格")
        self.reader_pages = validate_pages(self.reader_pages)
        self.news_feeds = validate_pages(self.news_feeds)
        for origin in self.origins:
            parsed = urlsplit(origin)
            if (
                parsed.path
                or not parsed.netloc
                or "*" in origin
                or origin != f"{parsed.scheme}://{parsed.netloc}"
            ):
                raise ValueError("浏览器来源必须是明确的协议、主机和端口")
        for endpoint in (self.model_url, self.searxng, *self.origins):
            if not endpoint:
                continue
            loc = urlsplit(endpoint)
            local = loc.scheme == "http" and loc.hostname in {
                "localhost",
                "127.0.0.1",
                "::1",
            }
            if (
                not loc.hostname
                or loc.username is not None
                or loc.query
                or loc.fragment
                or (loc.scheme != "https" and not local)
            ):
                raise ValueError("上游地址须为 HTTPS 或本机 HTTP 地址")
        return self

    @classmethod
    def from_env(cls, *, gateway: Path | None = None):
        env = os.environ
        try:
            credentials = json.loads(env.get("MEW_WEB_CREDENTIALS", "[]"))
            identity = json.loads(env.get("MEW_WEB_JWT", "null"))
        except ValueError:
            raise ValueError("访问凭证配置必须是合法 JSON") from None
        model_url = env.get("MEW_WEB_MODEL_URL", "https://api.openai.com/v1")
        api_key = env.get("MEW_WEB_MODEL_KEY", "")
        model = env.get("MEW_WEB_MODEL", "")
        # 只读取运维明确指定的可信文件，绝不自动发现当前目录或租户工作区的配置。
        path = gateway.resolve() if gateway else env.get("MEW_WEB_MODEL_CONFIG")
        if path:
            if not Path(path).is_absolute() or env.get("MEW_WEB_MODEL_URL") or api_key:
                raise ValueError(
                    "MEW_WEB_MODEL_CONFIG 须为绝对路径，不能同时配置网关地址或密钥"
                )
            try:
                cfg = load_config(Path(path))
            except (ConfigError, ValueError, TypeError, RecursionError):
                raise ValueError("无法加载 MEW_WEB_MODEL_CONFIG") from None
            if cfg.protocol != "openai":
                raise ValueError("MEW_WEB_MODEL_CONFIG 需使用 OpenAI 兼容协议")
            model_url, api_key, model = cfg.base_url, cfg.api_key, model or cfg.model
        return cls(
            credentials=credentials,
            jwt=identity,
            database_url=env.get(
                "MEW_WEB_DATABASE_URL", f"sqlite:///{Path.home() / '.mewcode-web.db'}"
            ),
            model_url=model_url,
            text_model=model,
            vision_model=env.get("MEW_WEB_VISION_MODEL", ""),
            api_key=api_key,
            tavily=env.get("MEW_WEB_TAVILY_KEY", ""),
            brave=env.get("MEW_WEB_BRAVE_KEY", ""),
            deepseek=env.get("MEW_WEB_DEEPSEEK_SEARCH_KEY", ""),
            searxng=env.get("MEW_WEB_SEARXNG_URL", ""),
            news_feeds=tuple(
                x.strip()
                for x in env.get("MEW_WEB_NEWS_FEEDS", "").split(",")
                if x.strip()
            ),
            reader_pages=tuple(
                page.strip()
                for page in env.get("MEW_WEB_READER_PAGES", "").split(",")
                if page.strip()
            ),
            origins=[
                s.strip()
                for s in env.get("MEW_WEB_ORIGINS", "").split(",")
                if s.strip()
            ],
            tool_calling=env.get("MEW_WEB_TOOL_CALLING", "true"),
            direct_retry=env.get("MEW_WEB_DIRECT_RETRY"),
            max_output_tokens=env.get("MEW_WEB_MAX_OUTPUT_TOKENS", "3072"),
            public_search=env.get("MEW_WEB_PUBLIC_SEARCH", "false"),
            rpm=env.get("MEW_WEB_RPM", "30"),
            concurrency=env.get("MEW_WEB_CONCURRENCY", "4"),
        )


class _LimitBody:
    """在 JSON 解析和图片解码前限制输入，兼容分块传输。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        length = headers.get(b"content-length", b"0")
        if not length.isdigit() or len(length) > 12 or int(length) > _MAX_BODY:
            return await JSONResponse({"detail": "请求体过大"}, 413)(
                scope, receive, send
            )
        size = 0

        async def bounded():
            nonlocal size
            event = await receive()
            size += len(event.get("body", b""))
            if size > _MAX_BODY:
                from fastapi import HTTPException

                raise HTTPException(413, "请求体过大")
            return event

        return await self.app(scope, bounded, send)


def _failure(status, message):
    headers = {"Cache-Control": "no-store"}
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse({"detail": message}, status_code=status, headers=headers)


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def create_app(settings: Settings | None = None, *, transport=None) -> FastAPI:
    cfg = settings or Settings.from_env()
    db = Store(cfg.database_url, cfg.rpm, cfg.concurrency)
    reader = Reader(cfg.reader_pages, transport=transport) if cfg.reader_pages else None
    feeds = Feeds(cfg.news_feeds, transport=transport) if cfg.news_feeds else None
    identities = {
        _hash(key.token.get_secret_value()): Owner(key.tenant, key.user)
        for key in cfg.credentials
    }

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            db.engine.dispose()

    app = FastAPI(title="Mew 通用助手", version="1.0", lifespan=lifespan)
    app.add_middleware(_LimitBody)
    if cfg.origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cfg.origins,
            allow_methods=["GET", "POST", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type"],
        )
    bearer = Depends(HTTPBearer(auto_error=False))

    async def authorized(
        response: Response, auth: HTTPAuthorizationCredentials | None = bearer
    ):
        owner = None
        if auth:
            if cfg.jwt:
                owner = await asyncio.to_thread(cfg.jwt.verify, auth.credentials)
            else:
                owner = identities.get(_hash(auth.credentials))
        if not owner:
            raise ServiceError(401, "访问令牌无效")
        response.headers["Cache-Control"] = "no-store"
        return owner

    principal = Depends(authorized)

    async def reserve(owner, chat=None):
        # 线程池里的事务无法随协程一起取消，必须等它取回票据再释放名额。
        pending = asyncio.create_task(asyncio.to_thread(db.reserve, owner, chat))
        try:
            return await asyncio.shield(pending)
        except asyncio.CancelledError:
            try:
                ticket = await asyncio.shield(pending)
                if not ticket.cached:
                    await asyncio.shield(asyncio.to_thread(db.release, ticket))
            except (ServiceError, SQLAlchemyError):
                pass
            raise

    @app.exception_handler(ServiceError)
    async def service_error(_: Request, error: ServiceError):
        return _failure(error.status, error.message)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, error):
        return _failure(422, "输入不符合接口要求")

    @app.exception_handler(SQLAlchemyError)
    async def database_error(_: Request, error):
        return _failure(503, "数据服务暂时不可用")

    def make_research(http):
        return Research(
            Sources(
                http,
                tavily=cfg.tavily,
                brave=cfg.brave,
                deepseek=cfg.deepseek,
                searxng=cfg.searxng,
                public=cfg.public_search,
                feeds=feeds,
            ),
            reader=reader,
        )

    @app.get("/healthz")
    async def health():
        return {"status": "ok"}

    @app.get("/v1/capabilities")
    async def capabilities(owner: Owner = principal):
        return {
            "text": bool(cfg.text_model),
            "vision": bool(cfg.vision_model),
            "sources": [
                name
                for name in ("tavily", "brave", "searxng", "deepseek")
                if getattr(cfg, name)
            ]
            + (["wikipedia", "github"] if cfg.public_search else [])
            + (["rss"] if feeds else []),
            "preference_choices": preference_choices(),
            "max_images": 3,
            "max_body_bytes": _MAX_BODY,
        }

    @app.get("/v1/conversations")
    def conversations(
        owner: Owner = principal,
        offset: int = Param(0, ge=0),
        limit: int = Param(30, ge=1, le=100),
    ):
        return db.conversations(owner, offset, limit)

    @app.get("/v1/conversations/{ident}")
    def history(
        ident: UUID,
        owner: Owner = principal,
        offset: int = Param(0, ge=0),
        limit: int = Param(30, ge=1, le=100),
    ):
        return db.history(owner, str(ident), offset, limit)

    @app.delete("/v1/conversations/{ident}", status_code=204)
    def delete_chat(ident: UUID, owner: Owner = principal):
        db.remove(owner, str(ident))
        return Response(status_code=204)

    @app.get("/v1/preferences")
    def preferences(owner: Owner = principal):
        return db.preferences(owner)

    @app.patch("/v1/preferences")
    def edit_preferences(body: PreferencePatch, owner: Owner = principal):
        return db.update_preferences(owner, body.scope, body.changes)

    @app.delete("/v1/preferences", status_code=204)
    def delete_preferences(owner: Owner = principal):
        db.forget(owner)
        return Response(status_code=204)

    @app.post("/v1/search")
    async def search(query: Query, owner: Owner = principal) -> Report:
        ticket = await reserve(owner)
        try:
            async with httpx.AsyncClient(transport=transport, timeout=10) as http:
                return await make_research(http).search(query)
        finally:
            await asyncio.shield(asyncio.to_thread(db.release, ticket))

    async def generate(chat: Chat, owner: Owner, progress=None, *, model_evidence=None):
        ticket = await reserve(owner, chat)
        if ticket.cached is not None:
            return ticket.cached
        finished = False
        try:
            async with (
                asyncio.timeout(125),
                httpx.AsyncClient(
                    transport=transport, timeout=httpx.Timeout(65, connect=8)
                ) as http,
                httpx.AsyncClient(transport=transport, timeout=10) as search_http,
            ):
                model = Model(
                    http,
                    cfg.model_url,
                    cfg.text_model,
                    cfg.vision_model,
                    cfg.api_key,
                    cfg.tool_calling,
                    cfg.direct_retry,
                    cfg.max_output_tokens,
                )
                assistant = Assistant(model, make_research(search_http))
                answer = await assistant.answer(
                    chat,
                    history=ticket.history,
                    search_focus=ticket.search_focus,
                    preferences=ticket.preferences,
                    progress=progress,
                    model_evidence=model_evidence,
                )
            data = await asyncio.to_thread(db.finish, ticket, chat, answer)
            finished = True
            return data
        except UpstreamError as error:
            raise ServiceError(502, str(error)) from None
        except ValueError:
            raise ServiceError(422, "输入内容或图片无效") from None
        except TimeoutError:
            raise ServiceError(504, "本轮生成超时") from None
        finally:
            if not finished:
                await asyncio.shield(asyncio.to_thread(db.release, ticket))

    @app.post("/v1/chat", response_model=DiagnosticResponse | ChatResponse)
    async def chat(
        body: Chat, owner: Owner = principal, include_model_evidence: bool = False
    ):
        if not include_model_evidence:
            return await generate(body, owner)
        if not body.temporary:
            raise ServiceError(422, "仅临时对话可核对发送给模型的搜索证据")
        inputs: list[Evidence] = []
        data = await generate(body, owner, model_evidence=inputs)
        return {**data, "model_evidence": inputs}

    @app.post(
        "/v1/chat/stream",
        response_class=StreamingResponse,
        responses={
            200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}
        },
    )
    async def stream(body: Chat, owner: Owner = principal):
        async def events():
            queue = asyncio.Queue()

            async def produce():
                try:
                    result = await generate(body, owner, queue.put_nowait)
                    queue.put_nowait({"stage": "done", "data": result})
                except ServiceError as error:
                    queue.put_nowait(
                        {
                            "stage": "error",
                            "status": error.status,
                            "detail": error.message,
                        }
                    )
                except Exception:  # noqa: BLE001 — SSE 已发响应头，不能泄露内部异常。
                    queue.put_nowait(
                        {"stage": "error", "status": 500, "detail": "生成失败"}
                    )

            task = asyncio.create_task(produce())
            try:
                while True:
                    try:
                        item = await asyncio.wait_for(queue.get(), 12)
                    except TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    yield "data: " + json.dumps(item, ensure_ascii=False) + "\n\n"
                    if item["stage"] in {"done", "error"}:
                        break
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    return app


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config",
        type=Path,
        help="可信项目的模型配置文件，优先于 MEW_WEB_MODEL_CONFIG。不会自动查找",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=os.getenv("MEW_WEB_PORT", "8080"),
        help="本机监听端口，默认使用 MEW_WEB_PORT 或 8080",
    )
    options = parser.parse_args(argv)
    if not 1 <= options.port <= 65535:
        parser.error("监听端口须为 1 至 65535")
    try:
        cfg = Settings.from_env(gateway=options.config)
    except (ValueError, RuntimeError, OSError):
        parser.error(
            "无法读取服务配置。请检查访问凭证与可信模型配置，"
            "不要将配置文件与 MEW_WEB_MODEL_URL 或 MEW_WEB_MODEL_KEY 混用"
        )
    uvicorn.run(create_app(cfg), host="127.0.0.1", port=options.port)


if __name__ == "__main__":
    main()
