"""浏览器安全策略、调用约束及普通模型兼容。"""

import json

import httpx
import pytest

from .test_assistant import hit, reply, run
from .test_service import A, auth, client


def settings(monkeypatch, tmp_path):
    from mewcode.web.api import Settings

    monkeypatch.setenv(
        "MEW_WEB_CREDENTIALS", json.dumps([{"tenant": "team", "user": "a", "token": A}])
    )
    monkeypatch.setenv("MEW_WEB_DATABASE_URL", f"sqlite:///{tmp_path / 'browser.db'}")
    monkeypatch.setenv(
        "MEW_WEB_ORIGINS", "https://chat.example.org,http://localhost:5173"
    )
    monkeypatch.setenv("MEW_WEB_MODEL", "text")
    monkeypatch.setenv("MEW_WEB_TAVILY_KEY", "credential")
    monkeypatch.setenv("MEW_WEB_TOOL_CALLING", "false")
    return Settings.from_env()


async def test_cors_explicit_origins_only(monkeypatch, tmp_path):
    from mewcode.web.api import create_app

    app = create_app(settings(monkeypatch, tmp_path))
    async with client(app) as c:
        for origin, ok in [
            ("http://localhost:5173", True),
            ("https://chat.example.org", True),
            ("https://chat.example.org.other.net", False),
        ]:
            res = await c.options(
                "/v1/chat",
                headers={
                    "Origin": origin,
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "authorization,content-type",
                },
            )
            assert (res.headers.get("access-control-allow-origin") == origin) == ok


def test_invalid_browser_config_is_not_accepted(monkeypatch, tmp_path):
    from mewcode.web.api import Settings

    settings(monkeypatch, tmp_path)
    monkeypatch.setenv("MEW_WEB_ORIGINS", "*")
    with pytest.raises(ValueError):
        Settings.from_env()


async def test_no_tool_mode_retrieves_before_first_generation(monkeypatch, tmp_path):
    from mewcode.web.api import create_app

    requests = []

    def respond(request):
        requests.append(request.url.path)
        if request.url.host == "api.tavily.com":
            return hit()
        body = json.loads(request.content)
        assert not body.get("tools")
        assert "docs.example.org" in str(body["messages"][-1])
        return reply("支持 [S1]")

    app = create_app(
        settings(monkeypatch, tmp_path), transport=httpx.MockTransport(respond)
    )
    async with client(app) as c:
        result = await c.post(
            "/v1/chat",
            headers=auth(),
            json={"message": "FastAPI", "search": "required"},
        )
        assert result.status_code == 200 and result.json()["citations"][0]["id"] == "S1"
        assert requests == ["/search", "/v1/chat/completions"]


async def test_model_cannot_broaden_user_domain_or_date_restrictions():
    def upstream(request):
        body = json.loads(request.content)
        if request.url.host == "api.tavily.com":
            assert (
                body["include_domains"] == ["python.org"]
                and body["time_range"] == "week"
            )
            return hit()
        if body["messages"][-1]["role"] != "tool":
            return reply(
                None,
                call={
                    "queries": ["FastAPI"],
                    "domains": ["example.org"],
                    "freshness": "year",
                },
            )
        return reply("未确认")

    result = await run(
        upstream,
        message="核查 FastAPI",
        search="required",
        search_options={"domains": ["python.org"], "freshness": "week"},
    )
    assert result.search_calls == 1 and not result.citations


async def test_transform_input_does_not_force_news_lookup():
    def respond(request):
        assert not json.loads(request.content).get("tools")
        return reply("新标题")

    result = await run(respond, message="请将下面的新闻标题翻译成英文：今日天气")
    assert result.search_calls == 0 and result.answer == "新标题"


async def test_model_cannot_expand_search_using_unrelated_embedded_instructions():
    calls = []

    def respond(request):
        if request.url.host != "llm.test":
            calls.append(json.loads(request.content)["query"])
            return hit()
        body = json.loads(request.content)
        if body["messages"][-1]["role"] != "tool":
            return reply(None, call={"queries": ["FastAPI"]})
        if body.get("tools"):
            return reply(None, call={"queries": ["unrelated confidential zebra"]})
        return reply("FastAPI [S1]")

    result = await run(respond, message="FastAPI", search="required")
    assert calls == ["FastAPI"] and result.citations
