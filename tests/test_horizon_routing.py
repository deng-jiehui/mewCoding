"""调度评测不启动执行者，显式规则、预算与项目隔离单独计分。"""

import copy
import json
from dataclasses import replace

import httpx
import pytest

from mewcode.config import Config
from mewcode.evaluation.horizon import routing


def local():
    return Config("openai", "fixture", "http://localhost:9292/v1", "hidden-test-key")


def test_frozen_labels_are_balanced_and_disjoint():
    prompts = []
    for split, cases in routing.SPLITS.items():
        assert split in {"dev", "holdout", "ambiguous"}
        assert len(cases) >= 12 and sum(c.parallel for c in cases) * 2 == len(cases)
        prompts.extend(c.prompt for c in cases)
        assert any(case.block for case in cases) == (split != "ambiguous")
    assert len(set(prompts)) == len(prompts)


async def test_router_uses_only_synthetic_inputs_and_cannot_execute_workers():
    calls = []

    def reply(request):
        body = json.loads(request.content)
        calls.append(body)
        assert not body.get("tools")
        assert body["messages"][-1]["content"] in {
            x.prompt for x in routing.SPLITS["dev"]
        }
        assert "def " not in str(body)
        data = {"tasks": ["读取任务队列", "找出重试策略"]}
        first = {"delta": {"content": json.dumps(data)}, "finish_reason": "stop"}
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text="data: " + json.dumps({"choices": [first]}) + "\n\ndata: [DONE]\n\n",
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        result = await routing.trial(local(), "dev", client)
    assert len(calls) == result["requests"] > 0
    assert all(r["requests"] <= 1 for r in result["rows"])
    assert "hidden-test-key" not in json.dumps(result)
    assert "读取任务队列" not in json.dumps(result, ensure_ascii=False)
    assert routing.regrade(result) == result
    corrupt = copy.deepcopy(result)
    corrupt["rows"][0]["mode"] = "invented"
    with pytest.raises(ValueError):
        routing.regrade(corrupt)
    for key in ("rows", "suite"):
        with pytest.raises(ValueError):
            routing.regrade({**result, key: result[key][:-1]})


async def test_budget_preferences_and_current_explicit_instruction():
    tasks = [
        routing.Scenario("请几个子智能体并行检查两个模块", True, prefer_solo=True),
        routing.Scenario("检查前端和数据库", False, prefer_solo=True, block=True),
        routing.Scenario("并行检查服务端和页面", False, remaining=4, block=True),
        routing.Scenario("检查前端和数据库的契约", False, no_tools=True),
    ]
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: pytest.fail())
    ) as client:
        for task in tasks:
            row = await routing.decide(local(), client, task)
            assert routing.passed(task, row)
            assert row["requests"] == 0
            if task.block:
                assert not routing.passed(task, {**row, "blocked": False})
            if task.no_tools:
                assert not routing.passed(task, {**row, "reads": 1})


async def test_refuse_external_endpoints_before_observing_the_suite():
    cfg = replace(local(), base_url="https://external.example")
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: pytest.fail())
    ) as client:
        with pytest.raises(ValueError):
            await routing.trial(cfg, "dev", client)


async def test_local_qwen_planning_keeps_the_token_limit_for_the_structured_decision():
    actual = []

    def model(req):
        body = json.loads(req.content)
        actual.append(body)
        choice = {
            "delta": {"content": '{"tasks":["核对数据读入","核对交互状态"]}'},
            "finish_reason": "stop",
        }
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text="data: " + json.dumps({"choices": [choice]}) + "\n\ndata: [DONE]\n\n",
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
        result = await routing.trial(
            replace(local(), model="Qwen3.5-4B"), "dev", client
        )
    assert result["requests"] == len(actual) and actual
    for call in actual:
        assert call["max_tokens"] == 192 and "tools" not in call
        assert call["chat_template_kwargs"] == {"enable_thinking": False}


async def test_routing_hint_does_not_override_an_explicit_budget_or_other_providers():
    from mewcode.providers.base import SystemBlock
    from mewcode.providers.openai import OpenAIProvider
    from mewcode.subagent.coordination import _PLANNER

    cfg = replace(local(), model="Qwen3.5-4B")
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: pytest.fail())
    ) as http:
        plain = OpenAIProvider(cfg, http)
        assert "chat_template_kwargs" not in plain._payload([], _PLANNER, [])
        for settings in (
            replace(cfg, thinking_budget=128),
            replace(cfg, model="unrelated"),
            replace(cfg, base_url="https://api.example.org"),
            replace(
                cfg,
                collaboration=cfg.collaboration.model_copy(
                    update={"local_action_choice": False}
                ),
            ),
        ):
            provider = OpenAIProvider(settings, http)
            body = provider._payload(
                [], [SystemBlock(_PLANNER, short_decision=True)], []
            )
            assert "chat_template_kwargs" not in body


def test_ambiguous_planner_cases_include_both_outcomes_without_fixed_rule_labels():
    from mewcode.subagent.coordination import route

    items = routing.SPLITS["ambiguous"]
    assert len(items) >= 12
    assert sum(item.parallel for item in items) * 2 == len(items)
    assert all(route(item.prompt).mode == "assess" for item in items)
    assert all(not item.no_tools and not item.prefer_solo for item in items)
