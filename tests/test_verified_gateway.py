"""公开仓库远端评测默认关闭，使用临时工作区和共享调用预算。"""

import json

import httpx
import pytest

from mewcode.evaluation.verified import driver


def options(tmp_path, *flags, url="https://model.example/v1"):
    cfg = tmp_path / "test.yaml"
    cfg.write_text(
        f'protocol: openai\nmodel: test\napi_key: dontlog\nbase_url: "{url}"\n'
        "system_prompt: not_a_test_instruction\n",
        encoding="utf-8",
    )
    return driver.arguments(
        [
            "run",
            "--config",
            str(cfg),
            "--data",
            str(tmp_path),
            "--output",
            str(tmp_path / "trial"),
            "--case",
            "sphinx-doc__sphinx-7590",
            "--task-calls",
            "6",
            "--max-calls",
            "6",
            "--group",
            "solo",
            *flags,
        ]
    )


async def test_remote_requires_a_distinct_opt_in(tmp_path, monkeypatch):
    monkeypatch.setattr(driver, "resolve_image", lambda name: "image")
    with pytest.raises(ValueError):
        await driver.run(options(tmp_path))
    assert not (tmp_path / "trial").exists()


@pytest.mark.parametrize(
    "url",
    [
        "http://model.example/v1",
        "https://:p@model.example/v1",
        "https://model.example/v1?a=b",
    ],
)
async def test_refuses_embedded_credentials_and_insecure_remote_urls(
    tmp_path, monkeypatch, url
):
    monkeypatch.setattr(driver, "resolve_image", lambda name: "image")
    with pytest.raises(ValueError):
        await driver.run(options(tmp_path, "--allow-remote", url=url))
    assert not (tmp_path / "trial").exists()


async def test_actual_loop_only_sends_fixture_and_counts_failed_connections(
    tmp_path, monkeypatch
):
    from mewcode.evaluation.horizon import replay_verified

    key = "sphinx-doc__sphinx-7590"
    file = "sphinx/entry.py"
    task = driver.Case(
        key,
        driver.ALL_CASES[key],
        {
            "problem_statement": "read sphinx/entry.py",
            "test_patch": "secret_test",
            "patch": "secret_gold",
        },
        {file: b"example = 123\n"},
        {},
    )
    (tmp_path / "not_part_of_the_fixture.py").write_text("sensitive_example")
    seen = []

    def handle(req):
        seen.append(json.loads(req.content))
        if len(seen) == 1:
            raise httpx.ConnectError("offline")
        first = len(seen) == 2
        if first:
            delta = {
                "tool_calls": [
                    {
                        "id": "r",
                        "index": 0,
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": json.dumps({"path": file}),
                        },
                    }
                ]
            }
        else:
            delta = {"content": "ok"}
        event = {
            "choices": [
                {"delta": delta, "finish_reason": "tool_calls" if first else "stop"}
            ]
        }
        return httpx.Response(
            200, text="data: " + json.dumps(event) + "\n\ndata: [DONE]\n\n"
        )

    monkeypatch.setattr(
        driver,
        "model_client",
        lambda cfg: httpx.AsyncClient(transport=httpx.MockTransport(handle)),
    )
    monkeypatch.setattr(driver, "resolve_image", lambda name: "image")
    monkeypatch.setattr(driver.Case, "load", lambda *_: task)
    monkeypatch.setattr(driver, "grade", lambda *args: {"resolved": False})
    opts = options(tmp_path, "--allow-remote", "--connect-retries", "1")
    assert await driver.run(opts) == 1
    assert len(seen) == 3 and "example = 123" in str(seen[-1])
    for forbidden in (
        "not_a_test_instruction",
        "secret_test",
        "secret_gold",
        "dontlog",
        "sensitive_example",
        "mew-swe-",
    ):
        assert forbidden not in str(seen)
    row = json.loads((opts.output / "results.json").read_text("utf-8"))[0]
    assert row["requests"] == 3 and row["calls"][0]["retried"]
    meta = replay_verified.metadata(opts.output)
    assert meta["policy_version"] == "swe-verified-long-remote-1"
    assert meta["endpoint_type"] == "remote" and meta["connect_retries"] == 1
    assert all(x not in str(meta) for x in ("dontlog", "model.example"))
    meta["endpoint_type"] = "local"
    (opts.output / "manifest.json").write_text(json.dumps(meta))
    with pytest.raises(ValueError):
        replay_verified.metadata(opts.output)
