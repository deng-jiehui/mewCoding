"""网页搜索服务契约和权限接入。"""

import asyncio
import json

import httpx
import pytest

from mewcode.config import WebSearchConfig
from mewcode.permission import PermissionEngine
from mewcode.tools import ToolContext, default_registry


@pytest.fixture
def mock_search(monkeypatch):
    client = httpx.AsyncClient

    def install(handler):
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(
            transport=httpx.MockTransport(handler), **kw
        ))

    return install


@pytest.mark.parametrize("provider, url, fields, source", [
    ("deepseek", "https://api.deepseek.com/v1/tools/search",
     {"count": 1, "need_content": False},
     {"summary": "页面摘要", "snippet": "短摘要", "date": "2026-12-01"}),
    ("tavily", "https://api.tavily.com/search",
     {"max_results": 1, "search_depth": "basic", "include_published_date": True},
     {"content": "页面摘要", "published_date": "2026-12-01"}),
])
async def test_provider_request_and_response(provider, url, fields, source, mock_search, tmp_path):
    def respond(request):
        assert str(request.url) == url
        assert request.method == "POST"
        assert request.headers["Authorization"] == "Bearer search-test-key"
        assert json.loads(request.content) == {"query": "官方文档", **fields}
        return httpx.Response(200, json={"results": [
            {"url": "file:///tmp/example"},
            {"title": "官方文档", "url": "https://example.com/docs", **source},
            {"title": "其他文档", "url": "https://example.com/other"},
        ]})

    mock_search(respond)
    registry = default_registry(WebSearchConfig(provider, "search-test-key"))
    assert "web_search" in {spec.name for spec in registry.specs(read_only_only=True)}
    result = await registry.execute(ToolContext(tmp_path, allow_read_only=True), "web_search", {
        "query": " 官方文档 ", "max_results": 1,
    })

    assert not result.is_error, result.content
    assert json.loads(result.content) == {"provider": provider, "results": [{
        "title": "官方文档", "url": "https://example.com/docs",
        "snippet": "页面摘要", "published_at": "2026-12-01",
    }]}


@pytest.mark.parametrize("response, error", [
    (httpx.Response(200, json={"results": []}), None),
    (httpx.Response(200, text="not JSON"), "results"),
    (httpx.Response(429, text="sensitive upstream error"), "429"),
])
async def test_empty_results_and_provider_errors(response, error, mock_search, tmp_path):
    mock_search(lambda _: response)
    registry = default_registry(WebSearchConfig("deepseek", "search-test-key"))
    result = await registry.execute(ToolContext(tmp_path), "web_search", {"query": "Python"})
    if error is None:
        assert not result.is_error
        assert json.loads(result.content)["results"] == []
    else:
        assert result.is_error and error in result.content
        assert "sensitive upstream error" not in result.content


async def test_web_search_permission_and_validation(mock_search, tmp_path):
    def ask(name, detail):
        assert (name, detail) == ("web_search", "Python")
        answer = asyncio.get_running_loop().create_future()
        answer.set_result("n")
        return answer

    def unexpected_request(request):
        pytest.fail(f"意外发送搜索请求：{request.url}")

    mock_search(unexpected_request)
    assert default_registry().get("web_search") is None
    registry = default_registry(WebSearchConfig("deepseek", "search-test-key"))
    ctx = ToolContext(tmp_path, permission=PermissionEngine(tmp_path), permission_ask=ask)
    rejected = await registry.execute(ctx, "web_search", {"query": "Python"})
    invalid = await registry.execute(ctx, "web_search", {"query": "   "})
    assert rejected.is_error and "权限拒绝" in rejected.content
    assert invalid.is_error and "参数校验失败" in invalid.content
