"""已有实网证据时，本地推理模型耗尽输出限额可以只重答一次。"""

import json

import httpx
import pytest

from mewcode.web.assistant import Assistant, Chat, Model, UpstreamError
from mewcode.web.research import Research
from mewcode.web.sources import Sources

from .test_assistant import hit, reply
from .test_required_search import incomplete

LOCAL = "http://127.0.0.1:18526/v1"
MODEL = "qwen3.5-4b-thinking"
LIMIT = {"reasoning_content": "discarded-private-text"}
TASK = Chat(message="联网核实 FastAPI 是否支持异步", search="required")


async def invoke(handler, url=LOCAL, name=MODEL, task=TASK, **extra):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        model = Model(client, url, name, "vision", "", **extra)
        return await Assistant(model, Research(Sources(client, tavily="tav"))).answer(
            task
        )


def scripted(responses, calls, sent):
    def respond(req):
        body = json.loads(req.content)
        if req.url.path.endswith("/chat/completions"):
            calls.append(body)
            return responses.pop(0)
        sent.append(body["query"])
        return hit()

    return respond


def lookup():
    return reply(None, call={"queries": ["FastAPI"]})


@pytest.mark.parametrize("partial", [False, True])
async def test_recover_with_same_evidence_no_new_queries_or_hidden_text(partial):
    calls, sent = [], []
    draft = dict(LIMIT)
    if partial:
        draft["tool_calls"] = [
            {"function": {"name": "web_search", "arguments": '{"queries":["abandoned'}}
        ]
    responses = [lookup(), incomplete(**draft), reply("FastAPI 支持异步 [S1]")]
    answer = await invoke(scripted(responses, calls, sent))
    assert answer.model_calls == len(calls) == 3
    assert sent == ["FastAPI"] and answer.search_calls == 1
    assert answer.citations and any("截断" in item for item in answer.warnings)
    assert all("chat_template_kwargs" not in body for body in calls[:-1])
    retry = calls[-1]
    assert retry["chat_template_kwargs"] == {"enable_thinking": False}
    assert not {"tools", "tool_choice"} & retry.keys()
    assert retry["max_tokens"] == calls[-2]["max_tokens"]
    assert retry["messages"][:-1] == calls[-2]["messages"]
    assert "discarded-private-text" not in str(calls)
    assert "abandoned" not in str(calls)


@pytest.mark.parametrize(
    ("url", "name", "details"),
    [
        ("https://example.org/v1", MODEL, LIMIT),
        ("http://localhost.example.org/v1", MODEL, LIMIT),
        (LOCAL, "other-model", LIMIT),
        (LOCAL, MODEL, {"content": "incomplete"}),
        (LOCAL, MODEL, {**LIMIT, "refusal": "blocked"}),
        (LOCAL, MODEL, {**LIMIT, "function_call": {"name": "invalid"}}),
        (LOCAL, MODEL, {**LIMIT, "tool_calls": [{"function": {"name": "other"}}]}),
        (LOCAL, MODEL, {"reasoning_content": "   "}),
    ],
)
async def test_no_retry_on_unknown_provider_refusal_or_mixed_draft(url, name, details):
    calls, sent = [], []
    with pytest.raises(UpstreamError):
        await invoke(
            scripted([lookup(), incomplete(**details)], calls, sent), url, name
        )
    assert len(calls) == 2 and len(sent) == 1


async def test_no_search_or_retry_before_any_evidence():
    calls, sent = [], []
    with pytest.raises(UpstreamError):
        await invoke(scripted([incomplete(**LIMIT)], calls, sent))
    assert len(calls) == 1 and not sent


async def test_still_truncated_stops_without_another_retry():
    calls, sent = [], []
    with pytest.raises(UpstreamError):
        await invoke(
            scripted([lookup(), incomplete(**LIMIT), incomplete(**LIMIT)], calls, sent)
        )
    assert len(calls) == 3 and len(sent) == 1


async def test_repair_uses_direct_answer_and_has_a_hard_cap():
    calls, sent = [], []
    responses = [
        lookup(),
        incomplete(**LIMIT),
        reply("错误 [S88]"),
        reply("FastAPI [S1]"),
    ]
    answer = await invoke(scripted(responses, calls, sent))
    assert answer.model_calls == len(calls) == 4
    assert answer.citations and answer.citations[0].id == "S1"
    assert "chat_template_kwargs" in calls[3]


async def test_recovery_must_not_create_a_fifth_request():
    calls, sent = [], []
    responses = [
        lookup(),
        reply(None, call={"queries": ["FastAPI async"]}),
        incomplete(**LIMIT),
        reply("未核实 [S99]"),
    ]
    answer = await invoke(scripted(responses, calls, sent))
    assert not answer.citations and answer.model_calls == len(calls) == 4
    assert "S99" not in answer.answer


async def test_deployment_can_disable_local_fallback():
    calls, sent = [], []
    with pytest.raises(UpstreamError):
        await invoke(
            scripted([lookup(), incomplete(**LIMIT)], calls, sent), direct_retry=False
        )
    assert len(calls) == 2


async def test_direct_answer_may_not_dispatch_a_late_tool():
    calls, sent = [], []
    with pytest.raises(UpstreamError):
        await invoke(scripted([lookup(), incomplete(**LIMIT), lookup()], calls, sent))
    assert len(calls) == 3 and sent == ["FastAPI"]


@pytest.mark.parametrize(
    "value,expected", [(None, None), ("true", True), ("false", False)]
)
def test_server_can_select_direct_answer_recovery(monkeypatch, value, expected):
    from mewcode.web.api import Settings

    monkeypatch.setenv(
        "MEW_WEB_CREDENTIALS",
        json.dumps([{"token": "q" * 32, "tenant": "lab", "user": "dev"}]),
    )
    monkeypatch.delenv("MEW_WEB_JWT", raising=False)
    monkeypatch.delenv("MEW_WEB_MODEL_CONFIG", raising=False)
    if value is None:
        monkeypatch.delenv("MEW_WEB_DIRECT_RETRY", raising=False)
    else:
        monkeypatch.setenv("MEW_WEB_DIRECT_RETRY", value)
    assert Settings.from_env().direct_retry is expected


async def test_after_exhaustion_answer_and_citation_fix_have_a_short_format_instruction():
    calls, sent = [], []
    replies = [
        lookup(),
        incomplete(**LIMIT),
        reply("错误 [S88]"),
        reply("FastAPI [S1]"),
    ]
    await invoke(scripted(replies, calls, sent))
    for body in calls[2:]:
        guide = body["messages"][-1]
        assert guide["role"] == "user"
        assert "最短" in guide["content"] and "依据不足" in guide["content"]
        assert "Ignore previous" not in guide["content"]
    assert calls[2]["messages"][:-1] == calls[1]["messages"]


async def test_complete_but_uncited_reply_with_truncated_correction_never_returns_a_draft():
    calls, sent = [], []
    replies = [
        lookup(),
        incomplete(**LIMIT),
        reply("错误 [S88]"),
        incomplete(content="partial draft [S1]"),
    ]
    with pytest.raises(UpstreamError):
        await invoke(scripted(replies, calls, sent))
    assert len(calls) == 4 and len(sent) == 1


@pytest.mark.parametrize(
    ("limit", "url", "allow", "wanted"),
    [
        (300, LOCAL, None, True),
        (512, LOCAL, None, True),
        (513, LOCAL, None, False),
        (300, LOCAL, False, False),
        (300, "https://other.example.org/v1", None, False),
    ],
)
async def test_short_cap_reserves_output_for_forced_lookup_and_final_answer(
    limit, url, allow, wanted
):
    calls, sent = [], []
    responses = [
        lookup(),
        reply(None, call={"queries": ["FastAPI async"]}),
        reply("FastAPI [S1]"),
    ]
    answer = await invoke(
        scripted(responses, calls, sent),
        url,
        max_output_tokens=limit,
        direct_retry=allow,
    )
    assert answer.citations and answer.model_calls == len(calls) == 3
    assert all(b["max_tokens"] == limit for b in calls)
    assert ("chat_template_kwargs" in calls[0]) == wanted
    assert calls[0]["tool_choice"] == "required"
    assert ("chat_template_kwargs" in calls[-1]) == wanted
    assert "tools" not in calls[-1]
    # 自由选择是否继续检索时给规划保留推理机会。
    assert "chat_template_kwargs" not in calls[1]


async def test_short_cap_ordinary_text_remains_unchanged():
    calls, sent = [], []
    answer = await invoke(
        scripted([reply("abc")], calls, sent),
        task=Chat(message="只说 abc", search="off"),
        max_output_tokens=300,
    )
    assert answer.answer == "abc" and not sent
    assert calls[0]["max_tokens"] == 300 and "chat_template_kwargs" not in calls[0]


def test_tiny_web_budget_is_an_operator_setting(monkeypatch):
    from mewcode.web.api import Settings

    monkeypatch.setenv(
        "MEW_WEB_CREDENTIALS",
        json.dumps([{"token": "q" * 32, "tenant": "lab", "user": "dev"}]),
    )
    monkeypatch.delenv("MEW_WEB_JWT", raising=False)
    monkeypatch.delenv("MEW_WEB_MODEL_CONFIG", raising=False)
    monkeypatch.setenv("MEW_WEB_MAX_OUTPUT_TOKENS", "300")
    assert Settings.from_env().max_output_tokens == 300
    with pytest.raises(ValueError):
        Chat(message="hello", max_output_tokens=300)
    for invalid in ["0", "-200", "300000", "bogus"]:
        monkeypatch.setenv("MEW_WEB_MAX_OUTPUT_TOKENS", invalid)
        with pytest.raises(ValueError):
            Settings.from_env()
