"""编程工具经受控的在线服务联网，密钥只发给进程所选的后端。"""

import json
import secrets

import httpx
import pytest

from mewcode.config import load_config
from mewcode.errors import ConfigError
from mewcode.tools import ToolContext, default_registry
from mewcode.web.research import Query, Research
from mewcode.web.sources import Sources


def settings(tmp_path, monkeypatch, *, base="https://web.test/team/", extra=""):
    key = secrets.token_urlsafe(36)
    path = tmp_path / "mew.yaml"
    path.write_text(
        "protocol: openai\nmodel: default\napi_key: sample\n"
        "base_url: https://model.test/v1\nweb_search:\n  provider: mewcode\n" + extra,
        encoding="utf8",
    )
    monkeypatch.setenv("MEW_WEB_BASE_URL", base)
    monkeypatch.setenv("MEW_WEB_USER_TOKEN", key)
    return load_config(path).web_search, key


def test_configuration_only_uses_operator_endpoint_and_token(tmp_path, monkeypatch):
    cfg, token = settings(tmp_path, monkeypatch)
    assert cfg.base_url == "https://web.test/team"
    assert cfg.api_key == token and token not in repr(cfg)
    assert settings(tmp_path, monkeypatch, base="http://[::1]:8080")[0].base_url
    for value in (
        "",
        "http://public.test",
        "https://name:pw@web.test/",
        "https://web.test/?query",
        "http://127.0.0.1:bad",
        "http://localhost\\@external.test",
    ):
        with pytest.raises(ConfigError):
            settings(tmp_path, monkeypatch, base=value)
    for field in ("base_url", "api_key", "url"):
        with pytest.raises(ConfigError):
            settings(tmp_path, monkeypatch, extra=f"  {field}: https://other.test\n")


async def test_live_tool_routes_to_search_and_exposes_evidence(tmp_path, monkeypatch):
    cfg, token = settings(tmp_path, monkeypatch)
    registry = default_registry(cfg)
    spec = registry.get("web_search").spec()
    assert "max_results" in spec.parameters["properties"]
    seen = []
    original = httpx.AsyncClient

    async def route(req):
        assert str(req.url) == "https://web.test/team/v1/search"
        assert req.headers["Authorization"] == f"Bearer {token}"
        data = json.loads(req.content)
        seen.append(data)
        query = Query.model_validate(data)

        def search(req):
            assert "authorization" not in req.headers
            assert req.url.params["q"] == "Python contextlib"
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "url": "https://docs.python.org/3/library/contextlib.html",
                            "title": "Python contextlib",
                            "content": "Python documentation",
                        }
                    ],
                    "unresponsive_engines": [["provider", "do not echo details"]],
                },
            )

        async with original(transport=httpx.MockTransport(search)) as client:
            engine = Research(Sources(client, searxng="https://search.example"))
            report = await engine.search(query)
            return httpx.Response(200, json=report.model_dump(mode="json"))

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: original(transport=httpx.MockTransport(route), **kw),
    )
    data = {
        "query": " Python contextlib ",
        "topic": "code",
        "max_results": 3,
        "domains": ["Docs.Python.org"],
        "freshness": "year",
    }
    ctx = ToolContext(tmp_path, allow_read_only=True)
    for _ in range(2):
        result = await registry.execute(ctx, "web_search", data)
        assert not result.is_error, result.content
        info = json.loads(result.content)
        assert info["provider"] == "mewcode" and info["calls"] == 1
        assert info["results"][0]["id"] == "S1"
        assert info["results"][0]["snippet"] == "Python documentation"
        assert info["retrieved_at"] and info["attempts"][0]["status"] == "partial"
        assert info["warnings"] and info["guidance"]
        assert (
            "do not echo details" not in result.content and token not in result.content
        )
    for bad in ({"query": "token=sample"}, {"query": "a", "domains": ["127.0.0.1"]}):
        result = await registry.execute(ctx, "web_search", bad)
        assert result.is_error
    assert len(seen) == 2
    assert seen[0] == {
        "queries": ["Python contextlib"],
        "limit": 3,
        "topic": "code",
        "depth": "snippets",
        "domains": ["docs.python.org"],
        "freshness": "year",
    }


@pytest.mark.parametrize("status", [200, 302, 401, 429, 503])
async def test_failed_or_unexpected_response_cannot_redirect_or_leak(
    tmp_path, monkeypatch, status
):
    cfg, token = settings(tmp_path, monkeypatch)
    registry = default_registry(cfg)
    requests = []

    def respond(req):
        requests.append(req.url.host)
        return httpx.Response(
            status,
            headers={"location": "https://other.test/"},
            json={"diagnostic": token},
        )

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: client(transport=httpx.MockTransport(respond), **kw),
    )
    out = await registry.execute(
        ToolContext(tmp_path), "web_search", {"query": "Python contextlib"}
    )
    assert out.is_error and token not in out.content
    assert requests == ["web.test"]


def test_backend_accepts_long_identity_tokens_in_the_environment(tmp_path, monkeypatch):
    settings(tmp_path, monkeypatch)
    path = tmp_path / "mew.yaml"
    value = ".".join(secrets.token_urlsafe(190) for _ in range(3))
    monkeypatch.setenv("MEW_WEB_USER_TOKEN", value)
    assert load_config(path).web_search.api_key == value
    for bad in ("", "wrong", value + " \n", "x" * 8193):
        monkeypatch.setenv("MEW_WEB_USER_TOKEN", bad)
        with pytest.raises(ConfigError):
            load_config(path)


@pytest.mark.parametrize("corrupt", ["host", "mismatch", "zero", "empty", "time"])
def test_mismatched_search_reply_is_rejected(corrupt):
    from mewcode.tools.online_search import _feedback

    request = Query(queries=["Python"], domains=["python.org"])
    payload = {
        "queries": ["Python"],
        "retrieved_at": "2026-01-01T12:00:00+00:00",
        "calls": 1,
        "attempts": [
            {
                "engine": "searxng",
                "query": "Python",
                "index": 1,
                "returned": 1,
                "status": "ok",
            }
        ],
        "sources": [
            {
                "url": "https://python.org/",
                "host": "python.org",
                "id": "S1",
                "title": "Python",
                "excerpt": "documentation",
                "matched": [1],
            }
        ],
    }
    if corrupt == "host":
        payload["sources"][0]["url"] = "https://other.test/"
    elif corrupt == "mismatch":
        payload["queries"] = ["Different"]
    elif corrupt == "zero":
        payload["calls"] = 0
    elif corrupt == "empty":
        payload["sources"][0]["excerpt"] = " "
    else:
        payload["retrieved_at"] = "unknown"
    with pytest.raises(ValueError):
        _feedback(payload, request)
