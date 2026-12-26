"""真实仓库任务的隔离、归档与测试名称兼容。"""

import os
from pathlib import Path

import pytest

from mewcode.evaluation.verified.cases import CASES, Case, validate_filename
from mewcode.evaluation.verified.grader import grade, parse


@pytest.mark.parametrize(
    "name",
    [
        "../x.py",
        "/app.py",
        "app.py",
        "django/../a",
        "django//a",
        "D:/test.py",
        "django\\a.py",
        "django/.git/config",
        "django/x:readme",
        "django/NUL.py",
    ],
)
def test_visible_paths_are_relative_regular_files(name):
    with pytest.raises(ValueError):
        validate_filename(name, writable=True)
    validate_filename("django/db/models/fields.py", writable=True)
    with pytest.raises(ValueError):
        validate_filename("tests/private.py", writable=True)


def test_supports_django_method_old_name_and_docstring_alias():
    text = """test_one (migrations.test_auto.Changes.test_one)
Keep this first line. ... ok
test_two (constraints.tests.A.test_two) ... FAIL
test_optional (constraints.tests.A.test_optional) ... skipped 'no pg'
"""
    parsed = parse(text)
    assert parsed["test_one (migrations.test_auto.Changes)"] == "ok"
    assert parsed["Keep this first line."] == "ok"
    assert parsed["test_two (constraints.tests.A.test_two)"] == "FAIL"
    assert parsed["test_optional (constraints.tests.A.test_optional)"] == "skipped"
    assert not parse("OK\nok ... ok\n...")


def test_dataset_is_pinned_before_it_can_supply_patches(tmp_path):
    (tmp_path / "django__django-15268.json").write_text('{"patch":"forged"}')
    with pytest.raises(ValueError, match="哈希"):
        Case.load(tmp_path, "django__django-15268")


@pytest.mark.parametrize("ident", CASES)
def test_published_fail_to_pass_and_pass_to_pass(ident):
    if not (path := os.environ.get("MEW_TEST_SWE_DATA")) or not (
        image := os.environ.get("MEW_TEST_HORIZON_IMAGE")
    ):
        pytest.skip("需要已校验的公开数据、Django 快照和 Docker 镜像")
    task = Case.load(Path(path), ident)
    base = grade(task, {}, image)
    assert base["fixed"] == 0 and base["preserved"] == len(task.keep)
    assert not base["resolved"]
    after = grade(task, task.overlay("patch"), image)
    assert after["resolved"]
    assert after["fixed"] == len(task.fix)
    assert after["preserved"] == len(task.keep)
    assert grade(task, {}, image, visible=True)["ok"]


async def test_repository_access_policy_cannot_touch_hidden_files(tmp_path):
    from mewcode.evaluation.verified.driver import permissions
    from mewcode.tools import default_registry

    registry = default_registry()
    names = {"django/db/schema.py", "tests/placeholder.py", "README.rst"}
    guard = permissions(tmp_path, names)

    async def allowed(name, **arguments):
        return (
            await guard.decide(registry.get(name), arguments, None)
        ).action == "allow"

    assert await allowed("edit_file", path="./django/db/schema.py")
    assert not await allowed("edit_file", path="tests/placeholder.py")
    assert not await allowed("write_file", path="django/new.py")
    assert not await allowed("read_file", path="..\\hidden.patch")
    assert not await allowed("find_files", pattern="../*.json")
    assert not await allowed("search_code", path="../")
    assert await allowed("read_file", path="tests/placeholder.py")
    assert await allowed("find_files", path="django", pattern="**/*.py")
    assert await allowed("run_command", command="check")
    assert not await allowed("run_command", command="cat answers")


def test_patch_round_trip_including_missing_final_newline(tmp_path):
    import subprocess

    from mewcode.evaluation.verified.driver import make_patch

    name = "django/simple.py"
    dest = tmp_path / name
    dest.parent.mkdir(exist_ok=True)
    dest.write_bytes(b"old\n")
    patch = make_patch({name: b"old\n"}, {name: b"new"})
    assert "a/django/simple.py" in patch
    subprocess.run(
        ["git", "-c", "core.autocrlf=false", "apply", "-"],
        cwd=tmp_path,
        input=patch.encode(),
        check=True,
    )
    assert dest.read_bytes() == b"new"


def test_verified_uses_only_issue_text_and_original_tree():
    from mewcode.evaluation.verified.cases import Pin
    from mewcode.evaluation.verified.driver import prompt_for

    record = {
        "problem_statement": "reported behavior",
        "hints_text": "private hints",
        "test_patch": "answer",
        "patch": "gold",
        "FAIL_TO_PASS": "['private testcase']",
    }
    content = prompt_for(Case("example", Pin("", "", "", ""), record, {}, {}))
    assert "reported behavior" in content
    assert all(v not in content for k, v in record.items() if k != "problem_statement")


def test_existing_or_bad_download_never_overwrites_files(tmp_path):
    import hashlib

    from mewcode.evaluation.verified.prepare import acquire

    expected = hashlib.sha256(b"expected").hexdigest()
    target = tmp_path / "payload"
    with pytest.raises(ValueError):
        acquire(target, expected, lambda: b"other")
    assert not target.exists()
    acquire(target, expected, lambda: b"expected")
    acquire(target, expected, lambda: pytest.fail("本地副本存在"))
    target.write_bytes(b"original")
    with pytest.raises(ValueError):
        acquire(target, expected, lambda: b"replacement")
    assert target.read_bytes() == b"original"


def test_freeze_keeps_verified_driver_out_of_runtime_hash(tmp_path):
    from mewcode.evaluation.horizon.freeze import runtime_digest

    before = runtime_digest(tmp_path)
    path = tmp_path / "evaluation/verified/driver.py"
    path.parent.mkdir(parents=True)
    path.write_text("driver")
    assert before == runtime_digest(tmp_path)


async def test_real_loop_uses_visible_workspace_and_no_solution_in_request(
    tmp_path, monkeypatch
):
    import json
    from types import SimpleNamespace

    import httpx

    from mewcode.config import Config
    from mewcode.evaluation.verified import driver
    from mewcode.evaluation.verified.cases import Pin

    task = Case(
        "fixture",
        Pin("", "fingerprint", "", ""),
        {
            "problem_statement": "Fix the duplicate return",
            "patch": "private_solution",
            "test_patch": "private_assertion",
        },
        {"django/db/entry.py": b"original\n", "tests/public.py": b"ok"},
        {},
    )
    sent = []

    async def send(r):
        request = json.loads(r.content)
        assert "private_solution" not in r.content.decode()
        assert "private_assertion" not in r.content.decode()
        assert str(tmp_path) not in r.content.decode()
        sent.append(request)
        delta, finish = {"content": "ok"}, "stop"
        if len(sent) == 1:
            args = {"path": "django/db/entry.py", "content": "new\n"}
            tool = {
                "id": "t",
                "index": 0,
                "function": {"name": "write_file", "arguments": json.dumps(args)},
                "type": "function",
            }
            delta, finish = {"tool_calls": [tool]}, "tool_calls"
        chunk = {"choices": [{"delta": delta, "finish_reason": finish}]}
        return httpx.Response(
            200, text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n"
        )

    checks = []

    methods = ("fixture.tests.Public.test_check",)
    monkeypatch.setattr(driver, "public_methods", lambda task, image: methods)

    def grade(case, changed, image, *, visible=False, **kwargs):
        assert kwargs.get("methods") == (methods if visible else None)
        assert changed == {"django/db/entry.py": b"new\n"}
        checks.append(visible)
        return {"ok": True, "log": "checked"} if visible else {"resolved": False}

    monkeypatch.setattr(driver, "grade", grade)
    monkeypatch.setattr(
        driver,
        "model_client",
        lambda config: httpx.AsyncClient(transport=httpx.MockTransport(send)),
    )
    config = Config("openai", "fixture", "http://127.0.0.1:9999/v1", "not-a-secret")
    config.adaptive_learning = False
    options = SimpleNamespace(
        context_window=24576, max_tokens=2048, timeout=60, stage_calls=5, group="auto"
    )
    row, patch = await driver.solve(
        task, config, driver.Limits(5, 5), "sha", options, tmp_path / "out"
    )
    assert checks == [True, False]
    assert len(sent) == 2 and row["completed"] and not row["accepted"]
    assert "+new" in patch and "-original" in patch
