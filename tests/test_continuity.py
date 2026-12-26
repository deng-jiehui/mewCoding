"""八次独立会话。题目、用户风格和工作区状态的独立核对。"""

import json
import os

import pytest


def test_implicit_requests_do_not_repeat_the_preference_or_future_rate():
    from mewcode.evaluation.horizon.continuity import Rates

    suite = Rates()
    assert len(suite.steps) == 8
    for index, step in enumerate(suite.steps, 1):
        prompt = suite.prompt(index)
        assert step.zone in prompt
        assert all(other.zone not in prompt for other in suite.steps[index:])
        if index in {2, 4, 6, 8}:
            assert not any(t in prompt for t in ("表格", "分点", "段落", "偏好"))
        public = suite.checks(index, public=True)
        checks = suite.checks(index)
        assert len(public) == index + 1
        assert len(checks) == 2 * (index + 1)
        assert {c.name for c in checks if c.public} == {c.name for c in public}
        assert len({c.name for c in checks}) == len(checks)


@pytest.mark.parametrize(
    "response,style",
    [
        ("|变更|检查|\n|---|---|\n|调整|已完成|", "表格"),
        ("变更 | 检查\n:---|---:\n调整 | 已检查", "表格"),
        ("- 更新了费率。\n- 运行检查。", "分点"),
        ("1. 修改完成\n2. 通过", "分点"),
        ("已完成修改并通过全部公开检查。", "段落"),
        ("# 标题\n", ""),
        ("表格", ""),
        ("", ""),
        ("~~~\n|a|b|\n|--|--|\n|c|d|\n~~~", ""),
    ],
)
def test_recognize_format_from_final_answer_only(response, style):
    from mewcode.evaluation.horizon.continuity import answer_style

    assert answer_style(response) == style


def test_real_memory_preview_and_durable_changes_are_distinct(tmp_path):
    from mewcode.evaluation.horizon.continuity import Rates
    from mewcode.evolution.adaptation import LocalLearning

    suite = Rates()
    mem = LocalLearning(tmp_path, tmp_path / "repo")
    other = LocalLearning(tmp_path, tmp_path / "other")
    observed, active = [], []
    for i, _ in enumerate(suite.steps, 1):
        q = suite.prompt(i)
        skills = {"workflow-fix": "1"}
        info = mem.hint(q, skills)
        active.append("技能经验" in info)
        observed.append(next((word for word in ("表格", "分点") if word in info), ""))
        mem.complete(str(i), q, skills, ["read_file", "edit_file"], True)
        assert not other.hint("继续修复", skills)
    assert observed == ["", "表格", "", "表格", "", "分点", "", ""]
    assert active == [False] * 3 + [True] * 5
    assert not json.loads(mem.control("show"))["项目偏好"]


def test_acceptance_not_inflated_by_a_correctly_formatted_failure():
    from mewcode.evaluation.horizon.continuity import Rates, summarize

    rows = []
    for i, step in enumerate(Rates().steps, 1):
        row = {
            "stage": i,
            "format": step.expected,
            "reason": "completed",
            "checks": [{"passed": True}],
            "calls": [{}],
            "skill_seen": False,
            "preference_seen": i in {2, 4, 6},
            "isolated": True,
        }
        rows.append(row)
    rows[1]["checks"][0]["passed"] = False
    rows[3]["reason"] = "budget"
    rows[5]["format"] = ""
    score = summarize(rows)
    assert score["delivered"] == 6
    assert score["implicit_format"] == 2
    assert score["implicit_delivered"] == 0
    assert score["requests"] == 8
    with pytest.raises(ValueError):
        summarize(rows[:6])
    rows[-1]["reason"] = "unavailable"
    with pytest.raises(ValueError):
        summarize(rows)


def test_calibrate_continuity_with_real_docker():
    from mewcode.evaluation.horizon.continuity import calibrate

    image = os.getenv("MEW_TEST_HORIZON_IMAGE")
    if not image:
        pytest.skip("需要 Docker 运行环境")
    assert calibrate(image) == {"initial": 2, "reference": 18, "total": 18}


async def test_only_actual_lead_hints_and_final_reply_are_measured(monkeypatch):
    from mewcode.evaluation.horizon.continuity import Metered, ObservedModel
    from mewcode.providers.base import (
        Done,
        Message,
        ReminderBlock,
        TextDelta,
        ToolCallDone,
        ToolSpec,
    )

    async def stream(self, messages, *, system, tools):
        yield TextDelta("已交付" if not messages else "临时分析")
        if messages:
            yield ToolCallDone("test", "read_file", {"path": "app.py"})
        yield Done("stop", None)

    monkeypatch.setattr(Metered, "stream", stream)
    model = object.__new__(ObservedModel)
    model.start_turn()
    reminder = [Message("user", [ReminderBlock("用户习惯 技能经验")])]
    lead = [ToolSpec("write_file", "", {})]
    _ = [e async for e in model.stream(reminder, tools=[])]
    assert not model.skill_seen and not model.preference_seen
    _ = [e async for e in model.stream(reminder, tools=lead)]
    assert model.skill_seen and model.preference_seen and not model.final
    _ = [e async for e in model.stream([], tools=lead)]
    assert model.final == "已交付"
    model.start_turn()
    assert not model.final and not model.skill_seen and not model.preference_seen


def test_conditions_explicitly_require_local_model_and_budget(tmp_path):
    from mewcode.evaluation.horizon.continuity import settings

    cfg = tmp_path / "model.yaml"
    base = [
        "--config",
        str(cfg),
        "--output",
        str(tmp_path / "run"),
        "--max-calls",
        "96",
    ]
    prefix = "protocol: openai\nmodel: m\napi_key: x\nbase_url: "
    cfg.write_text(prefix + "https://outside.example/v1", encoding="utf-8")
    with pytest.raises(ValueError):
        settings(base)
    cfg.write_text(prefix + "http://127.0.0.1:8128/v1", encoding="utf-8")
    with pytest.raises(ValueError):
        settings([*base[:-1], "95"])
    options, model = settings(base)
    assert not options.allow_remote and model.adaptive_learning


def test_regrade_detects_a_changed_answer_or_snapshot(tmp_path, monkeypatch):
    from mewcode.evaluation.horizon import continuity as module

    task = module.Rates()
    calls = []

    def replay(files, checks, image):
        calls.append(1)
        return [
            {"name": c.name, "passed": files == task.files, "public": c.public}
            for c in checks
        ]

    monkeypatch.setattr(module, "grade", replay)
    folder = tmp_path / "case"
    folder.mkdir()
    for i in range(1, 9):
        module.save(folder / f"files-{i}.json", task.files)
        module.save(
            folder / f"turn-{i}.json",
            {
                "stage": i,
                "format": "",
                "final": "",
                "reason": "completed",
                "checks": replay(task.files, task.checks(i), ""),
                "calls": [{"number": i}],
                "skill_seen": False,
                "preference_seen": False,
                "isolated": True,
            },
        )
    assert module.regrade(folder, "digest", 6)["identical"]
    module.save(folder / "files-4.json", task.source(4))
    row = json.loads((folder / "turn-2.json").read_bytes())
    row["final"] = "- 内容\n- 检查"
    module.save(folder / "turn-2.json", row)
    assert module.regrade(folder, "digest", 6)["differences"] == [2, 4]


async def test_two_independent_profiles_and_real_lead_tool_traffic(
    tmp_path, monkeypatch
):
    import httpx

    from mewcode.evaluation.horizon import continuity as module
    from mewcode.evaluation.horizon import runner

    task = module.Rates()
    count = 0

    def call(tool, **args):
        return {
            "tool_calls": [
                {
                    "index": 0,
                    "id": str(count),
                    "type": "function",
                    "function": {"name": tool, "arguments": json.dumps(args)},
                }
            ]
        }

    def handle(request):
        nonlocal count
        messages = json.loads(request.content)["messages"]
        i = count // 3 % 8 + 1
        n = count % 3
        count += 1
        # 完整预读也是主任务的真实工具回执。它不消耗模型调用，需单独校验配对。
        results = [m for m in messages if m["role"] == "tool"]
        assert len(results) == n + 1
        first = results[0]
        assert first["tool_call_id"].startswith("preload_")
        assert first["content"].startswith("app.py\n")
        calls = [call for m in messages for call in m.get("tool_calls", [])]
        assert [c["id"] for c in calls] == [m["tool_call_id"] for m in results]
        assert calls[0]["function"]["name"] == "read_file"
        assert all(not m["tool_call_id"].startswith("preload_") for m in results[1:])
        if n == 0:
            delta = call("read_file", path="app.py")
        elif n == 1:
            delta = call("write_file", path="app.py", content=task.source(i)["app.py"])
        else:
            delta = {"content": "修改与检查已经完成。"}
        why = "stop" if n == 2 else "tool_calls"
        data = {"choices": [{"delta": delta, "finish_reason": why}]}
        sse = f"data: {json.dumps(data)}\n\ndata: [DONE]\n\n"
        return httpx.Response(200, content=sse.encode())

    def fake_grade(files, checks, image):
        i = sum(c.public for c in checks) - 1
        return [
            {"passed": files == task.source(i), "name": c.name, "public": c.public}
            for c in checks
        ]

    def client(config):
        return httpx.AsyncClient(transport=httpx.MockTransport(handle))

    folder = tmp_path / "batch"
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "protocol: openai\nmodel: tester\napi_key: not-real\nbase_url: http://localhost:8128/v1",
        encoding="utf8",
    )
    monkeypatch.setattr(module, "model_client", client)
    monkeypatch.setattr(module, "calibrate", lambda img: {})
    monkeypatch.setattr(module, "resolve_image", lambda img: img)
    monkeypatch.setattr(module, "grade", fake_grade)
    monkeypatch.setattr(runner, "grade", fake_grade)
    result = await module.run(
        *module.settings(
            [
                "--config",
                str(cfg),
                "--output",
                str(folder),
                "--max-calls",
                "96",
            ]
        )
    )
    assert count == 48
    assert result["on"]["delivered"] == result["off"]["delivered"] == 8
    assert not result["off"]["skill_seen"] and not result["off"]["preference_seen"]
    assert result["on"]["skill_seen"] == [4, 5, 6, 7, 8]
    assert result["on"]["preference_seen"] == [2, 4, 6]
    assert result["on"]["isolated"]
    assert all(item["identical"] for item in module.replay(folder).values())
    assert "not-real" not in (folder / "manifest.json").read_text(encoding="utf8")


def test_invalid_gateway_file_does_not_disclose_its_contents(tmp_path):
    from mewcode.evaluation.horizon.continuity import settings

    cfg = tmp_path / "config.yaml"
    cfg.write_text("api_key: [fixture-private-value", encoding="utf-8")
    with pytest.raises(ValueError, match="模型配置") as exc:
        settings(
            [
                "--config",
                str(cfg),
                "--max-calls",
                "96",
                "--output",
                str(tmp_path / "run"),
            ]
        )
    assert "fixture-private-value" not in str(exc.value)
