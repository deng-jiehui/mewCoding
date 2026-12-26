"""SWE-bench Verified 中标注超过四小时的任务。"""

import json
import os
from pathlib import Path

import pytest

from mewcode.evaluation.horizon.replay_verified import restore
from mewcode.evaluation.verified.cases import LONG, Case, validate_filename
from mewcode.evaluation.verified.driver import make_patch, permissions
from mewcode.evaluation.verified.grader import grade
from mewcode.evaluation.verified.pytest_results import mapped, parse_report


def test_all_three_long_repositories_are_pinned():
    assert set(LONG) == {
        "pydata__xarray-6992",
        "sphinx-doc__sphinx-7590",
        "sympy__sympy-13878",
    }
    for name, pin in LONG.items():
        assert name.startswith(pin.repo.replace("/", "__") + "-")
        assert len(pin.archive) == len(pin.record) == 64 and len(pin.revision) == 40


@pytest.mark.parametrize(
    "name",
    [
        "django/core.py",
        "xarray/../../app.py",
        "Xarray/core.py",
        "xarray/tests/test_dataset.py",
        "xarray/conftest.py",
        "xarray/core/test_secret.py",
        "xarray/tests.py",
        "xarray/_tests/helper.py",
    ],
)
def test_source_only_validation_is_bound_to_repository(name):
    with pytest.raises(ValueError):
        validate_filename(name, writable=True, source="xarray")


async def test_policy_allows_reading_but_not_replacing_tests(tmp_path):
    from mewcode.tools import ToolContext, default_registry

    src, test = "xarray/core.py", "xarray/tests/check.py"
    for name in (src, test):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"original")
    policy = permissions(tmp_path, {src, test}, source="xarray")
    ctx = ToolContext(tmp_path, permission=policy)
    reg = default_registry()
    assert not (await reg.execute(ctx, "read_file", {"path": test})).is_error
    for name in (test, src, "xarray/new.py", "django/core.py"):
        result = await reg.execute(ctx, "write_file", {"path": name, "content": "edit"})
        assert result.is_error == (name != src)
    assert (tmp_path / test).read_bytes() == b"original"
    assert (tmp_path / src).read_text() == "edit"
    await ctx.session.aclose()


def test_only_documented_short_ids_are_expanded():
    source = (
        "xarray/tests/test_dataset.py::TestDataset::test_setitem_using_list_errors["
    )
    short = source + "var_list1-data1-Empty"
    assert mapped("xarray", short) == short + " list of variables]"
    assert mapped("xarray", source + "Empty") == source + "Empty"
    assert mapped("sympy", "test_arcsin") == (
        "sympy/stats/tests/test_continuous_rv.py::test_arcsin"
    )
    assert mapped("sphinx", "tests/test_domain_cpp.py::test_expressions") == (
        "tests/test_domain_cpp.py::test_expressions"
    )


def test_missing_skipped_and_teardown_errors_are_not_passes():
    ok = {"setup": "passed", "call": "passed", "teardown": "passed"}
    values = {
        "good": ok,
        "skip": {**ok, "call": "skipped"},
        "error": {**ok, "teardown": "failed"},
        "incomplete": {"call": "passed"},
    }
    out = "text\n@mew-pytest@" + json.dumps(values) + "\n"
    results, report = parse_report(out)
    assert {k for k, v in results.items() if v == "ok"} == {"good"}
    assert results["skip"] == results["error"] == results["incomplete"] == "invalid"
    assert report == "text"
    for malformed in (out + out, "ok", "text\n@mew-pytest@[]", "text\n@mew-pytest@{"):
        assert not parse_report(malformed)[0]


@pytest.mark.parametrize("name,pin", LONG.items())
def test_long_repo_reference_and_baseline(name, pin):
    path = os.environ.get("MEW_TEST_LONG_DATA")
    image = os.environ.get("MEW_TEST_LONG_IMAGE_" + pin.python.replace(".", ""))
    if not path or not image:
        pytest.skip("需要校验过的长任务快照和对应 Docker 镜像")
    task = Case.load(Path(path), name)
    assert task.record["difficulty"] == ">4 hours"
    assert task.source == pin.repo.split("/")[1]
    gold = task.overlay("patch")
    assert restore(task.base, make_patch(task.base, gold), source=task.source) == gold
    from mewcode.evaluation.verified.driver import calibrate_base

    initial, _ = calibrate_base(task, image)
    assert not initial["timed_out"] and not initial["invalid_tests"]
    assert not initial["resolved"] and not initial["fixed"]
    assert initial["preserved"] == len(task.keep) and not initial["missing"]
    assert grade(task, gold, image)["resolved"]
    assert grade(task, {}, image, visible=True)["ok"]


def test_only_public_run_excludes_item_added_by_xarray_test_patch():
    from types import SimpleNamespace

    from mewcode.evaluation.verified.pytest_results import selection

    file = "xarray/tests/test_dataset.py"
    original = file + "::TestDataset::test_getitem"
    added = file + "::TestDataset::test_set_index_deindexed_coords"
    repaired = file + "::TestDataset::test_reset_index_drop_dims"
    task = SimpleNamespace(
        source="xarray",
        keep=[original, added],
        fix=[repaired],
        pin=SimpleNamespace(tests=file),
    )
    assert dict(json.loads(selection(task, True))) == {original: original}
    assert set(dict(json.loads(selection(task, False)))) == {original, added, repaired}


def test_long_images_have_separate_hash_locks_and_no_unpinned_installs():
    from mewcode.evaluation.verified.environment import plan

    image39, files39, instructions39 = plan("3.9", "official")
    image310, files310, instructions310 = plan("3.10", "daocloud")
    assert "python@sha256:" in image39 and len(files39) == 27
    assert image310.startswith("docker.m.daocloud.io/") and len(files310) == 187
    assert all(len(v) == 64 for v in [*files39.values(), *files310.values()])
    legacy = instructions39["Dockerfile"].decode()
    assert "--no-index" in legacy and "--no-deps" in legacy
    assert b"--offline" in instructions310["Dockerfile"]
    entries = instructions310["explicit.txt"].decode().splitlines()
    assert entries[0] == "@EXPLICIT"
    assert len(entries) == 187
    assert all(line.startswith("file:///pkgs/") for line in entries[1:])
    assert "micromamba" not in instructions310["explicit.txt"].decode()
    assert any("/cdms2-" in line for line in entries)
    with pytest.raises(ValueError):
        plan("3.9", "unsafe\nFROM arbitrary")


def test_build_context_includes_only_locked_packages(tmp_path):
    import hashlib
    import tarfile
    from tempfile import TemporaryFile

    from mewcode.evaluation.verified.environment import pack

    (tmp_path / "user-key").write_bytes(b"private")
    (tmp_path / "a.whl").write_bytes(b"ok")
    files = {"a.whl": hashlib.sha256(b"ok").hexdigest()}
    with TemporaryFile() as data:
        pack(data, tmp_path, files, {"Dockerfile": b"FROM example"}, "deps")
        data.seek(0)
        with tarfile.open(fileobj=data) as archive:
            assert sorted(archive.getnames()) == ["Dockerfile", "deps/a.whl"]
    (tmp_path / "a.whl").write_bytes(b"corrupt")
    with TemporaryFile() as data, pytest.raises(ValueError, match="哈希"):
        pack(data, tmp_path, files, {"Dockerfile": b"FROM example"}, "deps")


def test_slow_call_keeps_timeout_marker_even_when_model_code_catches_it():
    complete = {"setup": "passed", "call": "passed", "teardown": "passed"}
    records = {"slow": {**complete, "timeout": True}, "fast": complete}
    values, _ = parse_report("\n@mew-pytest@" + json.dumps(records))
    assert values == {"slow": "timeout", "fast": "ok"}


def test_real_timer_does_not_drop_following_items(monkeypatch):
    from mewcode.evaluation.verified import pytest_results

    image = os.environ.get("MEW_TEST_LONG_IMAGE_39")
    if not image:
        pytest.skip("需要带 pytest 的 Python 3.9 镜像")
    name = "sympy__sympy-13878"
    path = LONG[name].tests
    code = "import time\ndef test_slow(): time.sleep(3)\ndef test_fast(): pass\n"
    task = Case(
        name,
        LONG[name],
        {"FAIL_TO_PASS": '["test_slow"]', "PASS_TO_PASS": '["test_fast"]'},
        {path: code.encode()},
        {},
    )
    monkeypatch.setattr(Case, "overlay", lambda *_: {})
    monkeypatch.setattr(pytest_results, "ITEM_SECONDS", 0.1)
    score = grade(task, {}, image)
    assert not score["resolved"]
    assert score["timed_out"] == score["failed_tests"] == ["test_slow"]
    assert score["preserved"] == 1 and not score["missing"]


def test_calibration_retries_only_a_timeout_in_the_broken_target(monkeypatch):
    from mewcode.evaluation.verified import driver

    recorded = []
    task = Case(
        "sympy__sympy-13878",
        LONG["sympy__sympy-13878"],
        {"FAIL_TO_PASS": '["slow"]', "PASS_TO_PASS": '["fast"]'},
        {},
        {},
    )

    def result(*_):
        recorded.append(True)
        return {
            "missing": 0,
            "fixed": 0,
            "preserved": 1,
            "timed_out": ["slow"] if len(recorded) == 1 else [],
        }

    monkeypatch.setattr(driver, "grade", result)
    score, attempts = driver.calibrate_base(task, "img")
    assert not score["timed_out"] and len(attempts) == 1
    assert attempts[0]["timed_out"] == ["slow"]
    assert len(recorded) == 2
    monkeypatch.setattr(driver, "grade", lambda *_: {**result(), "timed_out": ["slow"]})
    with pytest.raises(ValueError, match="超时"):
        driver.calibrate_base(task, "img")
    monkeypatch.setattr(
        driver, "grade", lambda *_: {**result(), "invalid_tests": ["slow"]}
    )
    with pytest.raises(ValueError, match="无效"):
        driver.calibrate_base(task, "img")
    monkeypatch.setattr(driver, "grade", lambda *_: {**result(), "timed_out": ["fast"]})
    with pytest.raises(ValueError, match="超时"):
        driver.calibrate_base(task, "img")
