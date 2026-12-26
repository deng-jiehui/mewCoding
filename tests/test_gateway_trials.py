"""网关实验只能显式开启，复判须核对真实端点类型、预算和计数。"""

import json

import httpx
import pytest

from mewcode.config import Config
from mewcode.evaluation.horizon import continuity, frames, research_trial

BASE = "https://gateway.example/v1"
TOKEN = "private-value-for-mock"


def config(url=BASE):
    return Config("openai", "model", url, TOKEN)


@pytest.mark.parametrize(
    "url",
    [
        "http://gateway.example/v1",
        "https://user:secret@gateway.example/v1",
        "https://gateway.example/v1?x=y",
        "https://gateway.example/v1#fragment",
        "https:///missing",
    ],
)
def test_explicit_gateway_does_not_allow_unsafe_or_missing_urls(url):
    with pytest.raises(ValueError):
        research_trial.validate(config(url), 32, allow_remote=True)


def test_remote_budget_and_flags_are_both_required():
    with pytest.raises(ValueError):
        research_trial.validate(config(), 32)
    with pytest.raises(ValueError):
        research_trial.validate(config(), 31, allow_remote=True)
    research_trial.validate(config(), 32, allow_remote=True)


def test_continuity_keeps_remote_conditions_and_never_serializes_the_key(tmp_path):
    path = tmp_path / "model.yaml"
    path.write_text(
        f"protocol: openai\napi_key: {TOKEN}\nmodel: demo\nbase_url: {BASE}\n"
    )
    args = [
        "--config",
        str(path),
        "--output",
        str(tmp_path / "trial"),
        "--max-calls",
        "96",
    ]
    with pytest.raises(ValueError):
        continuity.settings(args)
    opts, cfg = continuity.settings([*args, "--allow-remote"])
    data = continuity._condition("image", cfg, opts)
    assert data["endpoint_type"] == "remote" and data["schema"] == "continuity-remote-1"
    assert BASE not in str(data) and TOKEN not in str(data)


@pytest.mark.parametrize("error", [True, False])
async def test_web_bridge_reserves_before_each_call_and_records_only_usage(
    tmp_path, error
):
    journal = tmp_path / "model-calls.json"
    seen = []

    async def model(req):
        seen.append(str(req.url))
        assert seen == [BASE + "/chat/completions"]
        assert req.headers["Authorization"] == "Bearer " + TOKEN
        assert json.loads(journal.read_bytes())[0]["status"] == "interrupted"
        if error:
            raise httpx.ConnectError("test")
        return httpx.Response(
            200,
            json={
                "usage": {"prompt_tokens": 20, "completion_tokens": 4},
                "choices": [{"message": {"content": "private reply"}}],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
        with pytest.raises(ValueError):
            research_trial.Bridge(config(), client, 1)
        bridge = research_trial.Bridge(
            config(), client, 1, allow_remote=True, journal=journal
        )
        request = httpx.Request(
            "POST",
            "https://model.example/v1/chat/completions",
            json={"messages": [{"role": "user", "content": "private question"}]},
        )
        if error:
            with pytest.raises(httpx.ConnectError):
                await bridge(request)
        else:
            await bridge(request)
        with pytest.raises(ValueError):
            await bridge(request)
    records = json.loads(journal.read_bytes())
    assert len(records) == 1 and records[0]["number"] == 1
    assert "private" not in str(records) and BASE not in str(records)
    if error:
        assert records[0]["status"] == "ConnectError"
    else:
        assert records[0]["input_tokens"] == 20 and records[0]["output_tokens"] == 4
        assert records[0]["status"] == "http_200"


def test_frames_cannot_be_relabeled_as_a_local_model():
    info = frames._meta("fixture", "dev", 16, endpoint="remote")
    assert info["schema"] == "frames-direct-remote-1"
    assert info["endpoint_type"] == "remote"
    assert frames._meta("fixture", "dev", 16)["schema"] == "frames-direct-1"
    with pytest.raises(ValueError):
        frames._meta("fixture", "dev", 16, endpoint="other")


@pytest.mark.parametrize(
    "journal,expected",
    [
        ([], 1),
        ([{"number": 1, "status": "ConnectError"}], 1),
        ([{"number": True, "status": "http_200"}], 1),
        ([{"number": 2, "status": "http_200"}], 1),
        ([{"number": 1, "status": "http_200", "input_tokens": -1}], 1),
        ([{"number": 1, "status": "http_200", "output_tokens": True}], 1),
        ([{"number": 1, "status": "http_200", "text": "test"}], 1),
    ],
)
def test_incomplete_or_malformed_accounting_cannot_validate_a_success(
    journal, expected
):
    from mewcode.evaluation.horizon.gateway import verify_journal

    with pytest.raises(ValueError):
        verify_journal(journal, expected)
    verify_journal([{"number": 1, "status": "http_200"}], 1)
