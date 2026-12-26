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


def test_server_can_opt_in_to_one_trusted_agent_gateway(monkeypatch, tmp_path):
    from mewcode.web.api import Settings

    settings(monkeypatch, tmp_path)
    for key in ("MEW_WEB_MODEL", "MEW_WEB_MODEL_URL", "MEW_WEB_MODEL_KEY"):
        monkeypatch.delenv(key, raising=False)
    project = tmp_path / "mewcode.yaml"
    project.write_text(
        "protocol: openai\nmodel: fixture-text\nbase_url: https://gateway.example/v1/\n"
        "api_key: fixture-private-key\nsystem_prompt: should-not-be-forwarded\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    assert not Settings.from_env().text_model
    monkeypatch.setenv("MEW_WEB_MODEL_CONFIG", str(project))
    cfg = Settings.from_env()
    assert (cfg.model_url, cfg.text_model) == (
        "https://gateway.example/v1",
        "fixture-text",
    )
    assert cfg.api_key == "fixture-private-key"
    assert "fixture-private-key" not in repr(cfg)
    assert not cfg.vision_model
    monkeypatch.setenv("MEW_WEB_VISION_MODEL", "vision")
    monkeypatch.setenv("MEW_WEB_MODEL", "other")
    cfg = Settings.from_env()
    assert (cfg.text_model, cfg.vision_model) == ("other", "vision")
    assert "should-not-be-forwarded" not in repr(cfg)


@pytest.mark.parametrize(
    "invalid",
    ["foreign_url", "extra_key", "relative", "wrong_protocol", "invalid", "missing"],
)
def test_cannot_mix_gateway_key_or_silently_change_address(
    monkeypatch, tmp_path, invalid
):
    from mewcode.web.api import Settings

    settings(monkeypatch, tmp_path)
    for key in ("MEW_WEB_MODEL_URL", "MEW_WEB_MODEL_KEY"):
        monkeypatch.delenv(key, raising=False)
    text = (
        "protocol: openai\nmodel: model-name\nbase_url: https://first.example/v1\n"
        "api_key: private-value\n"
    )
    gateway = tmp_path / "explicit.yaml"
    if invalid == "foreign_url":
        monkeypatch.setenv("MEW_WEB_MODEL_URL", "https://second.example/v1")
    if invalid == "extra_key":
        monkeypatch.setenv("MEW_WEB_MODEL_KEY", "private-value")
    if invalid == "wrong_protocol":
        text = text.replace("openai", "anthropic")
    if invalid == "invalid":
        text = "api_key: [private-value"
    if invalid != "missing":
        gateway.write_text(text, encoding="utf-8")
    monkeypatch.setenv(
        "MEW_WEB_MODEL_CONFIG", gateway.name if invalid == "relative" else str(gateway)
    )
    with pytest.raises(ValueError, match="MEW_WEB_MODEL_CONFIG") as exc:
        Settings.from_env()
    assert "private-value" not in str(exc.value)


def test_cli_gateway_is_explicit_and_does_not_modify_environment(monkeypatch, tmp_path):
    import os

    from mewcode.web import api

    settings(monkeypatch, tmp_path)
    for key in (
        "MEW_WEB_MODEL",
        "MEW_WEB_MODEL_URL",
        "MEW_WEB_MODEL_KEY",
        "MEW_WEB_MODEL_CONFIG",
    ):
        monkeypatch.delenv(key, raising=False)
    auth_file = tmp_path / "trusted.yaml"
    auth_file.write_text(
        "protocol: openai\nmodel: fixture\nbase_url: https://gateway.example/v1\n"
        "api_key: for-local-test\n",
        "utf8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MEW_WEB_VISION_MODEL", "vision-name")
    received = []
    monkeypatch.setattr(api, "create_app", lambda cfg: cfg)
    monkeypatch.setattr(
        api.uvicorn, "run", lambda app, **options: received.append((app, options))
    )
    api.main(["--config", auth_file.name, "--port", "8134"])
    cfg, options = received.pop()
    assert options == {"host": "127.0.0.1", "port": 8134}
    assert cfg.text_model == "fixture" and cfg.api_key == "for-local-test"
    assert cfg.model_url == "https://gateway.example/v1"
    assert cfg.vision_model == "vision-name"
    assert "MEW_WEB_MODEL_CONFIG" not in os.environ
    monkeypatch.setenv("MEW_WEB_MODEL_URL", "https://different.example")
    with pytest.raises(SystemExit) as exc:
        api.main(["--config", str(auth_file)])
    assert exc.value.code == 2
    assert not received


def test_cli_help_does_not_need_credentials_or_start_service(monkeypatch, capsys):
    from mewcode.web import api

    monkeypatch.delenv("MEW_WEB_CREDENTIALS", raising=False)
    monkeypatch.setenv("MEW_WEB_MODEL_KEY", "not-for-help")
    with pytest.raises(SystemExit) as exc:
        api.main(["--help"])
    assert exc.value.code == 0
    text = capsys.readouterr().out
    assert "--config" in text and "not-for-help" not in text
