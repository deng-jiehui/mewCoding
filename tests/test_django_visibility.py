"""Django 的可见检查只选择能在原仓库实测的保留行为，不暴露验收补丁。"""

from types import SimpleNamespace

import pytest

from mewcode.evaluation.horizon.scoring import InfrastructureError
from mewcode.evaluation.verified import grader

TRACE = """\
test_a (app.tests.Case.test_a)
Readable name. ... ok
test_b (app.tests.Case)
Readable name. ... ok
test_c (app.tests.Case.test_c) ... ok
test_outdated (app.tests.Case) ... ok
Ran 4 tests in 0.4s
OK
"""
KEEP = ["Readable name.", "test_c (app.tests.Case)"]
LABELS = tuple(f"app.tests.Case.test_{c}" for c in "abc")


def case():
    return SimpleNamespace(
        pin=SimpleNamespace(tests="app.tests"), keep=KEEP.copy(), name="toy"
    )


def test_roster_uses_only_base_and_keeps_all_methods_with_the_same_docstring(
    monkeypatch,
):
    task = case()

    def baseline(target, edits, image, visible):
        assert target is task and not edits and visible
        return 0, TRACE

    monkeypatch.setattr(grader, "execute", baseline)
    assert grader.public_methods(task, "fixture") == LABELS


@pytest.mark.parametrize(
    "code,log",
    [
        (1, TRACE),
        (0, TRACE.replace("test_c", "test_d")),
        (0, TRACE.replace("Readable name. ... ok", "Readable name. ... FAIL", 1)),
        (0, TRACE.replace("app.tests", "other.tests")),
        (0, TRACE.replace("\nOK", "")),
        (0, ""),
    ],
)
def test_missing_or_untrustworthy_rosters_fail_closed(code, log, monkeypatch):
    monkeypatch.setattr(grader, "execute", lambda *a, **kw: (code, log))
    with pytest.raises(InfrastructureError):
        grader.public_methods(case(), "img")


@pytest.mark.parametrize(
    "log, ok",
    [
        (TRACE, True),
        (TRACE.replace("test_b", "test_unused"), False),
        (TRACE.replace("... ok", "... skipped", 1), False),
        (TRACE.replace("... ok", "... ERROR", 1), False),
    ],
)
def test_every_selected_method_must_be_reported_as_passing(log, ok, monkeypatch):
    monkeypatch.setattr(grader, "execute", lambda *a, **kw: (0, log))
    report = grader.grade(case(), {}, "img", visible=True, methods=LABELS)
    assert report["ok"] is ok


def test_formal_scoring_does_not_accept_a_reduced_selection(monkeypatch):
    monkeypatch.setattr(grader, "execute", lambda *a, **kw: pytest.fail("不得执行"))
    with pytest.raises(ValueError):
        grader.grade(case(), {}, "img", methods=LABELS)


@pytest.mark.parametrize(
    "labels", [(), ("--help",), ("other.tests.A.test_b",), ("app.tests.A.test_c;echo",)]
)
def test_only_concrete_methods_from_the_pinned_module_are_valid(labels):
    with pytest.raises(ValueError):
        grader.grade(case(), {}, "img", visible=True, methods=labels)


@pytest.mark.asyncio
async def test_check_reuses_the_roster_even_if_the_model_edits_the_files(
    tmp_path, monkeypatch
):
    from mewcode.evaluation.verified import driver

    task = case()
    name = "django/app.py"
    path = tmp_path / name
    path.parent.mkdir()
    path.write_bytes(b"initial\n")
    task.source = "django"
    task.base = {name: path.read_bytes()}
    seen = []

    def baseline(target, image):
        assert target is task and image == "img"
        seen.append("methods")
        return LABELS

    def check(target, edits, image, *, visible, methods=None):
        assert visible and methods == LABELS
        seen.append(edits.copy())
        return {"log": "ok", "ok": True}

    monkeypatch.setattr(driver, "public_methods", baseline, raising=False)
    monkeypatch.setattr(driver, "grade", check)
    tool = driver.PublicTests(task, {name}, "img")
    ctx = SimpleNamespace(cwd=tmp_path)
    assert not (await tool.run(ctx, "check")).is_error
    path.write_bytes(b"changed\n")
    assert not (await tool.run(ctx, "check")).is_error
    assert not (await tool.run(ctx, "check")).is_error
    assert seen == ["methods", {}, {name: b"changed\n"}]


@pytest.mark.asyncio
async def test_roster_failure_does_not_run_a_weaker_check(tmp_path, monkeypatch):
    from mewcode.evaluation.verified import driver

    def reject(*args):
        raise InfrastructureError("未采集")

    task = case()
    task.base = {}
    monkeypatch.setattr(driver, "public_methods", reject, raising=False)
    monkeypatch.setattr(driver, "grade", lambda *a, **kw: pytest.fail("不应评分"))
    tool = driver.PublicTests(task, set(), "img")
    output = await tool.run(SimpleNamespace(cwd=tmp_path), "check")
    assert tool.failed and output.is_error


@pytest.mark.asyncio
@pytest.mark.parametrize("reference_ok", [True, False])
async def test_calibration_keeps_reference_visible_and_formal_checks_separate(
    tmp_path, monkeypatch, reference_ok
):
    import json

    from mewcode.evaluation.verified import driver

    name = next(iter(driver.CASES))
    task = case()
    task.overlay = lambda field: {"django/a.py": b"reference"}
    seen = []

    def judge(target, edits, image, *, visible=False, methods=None):
        assert target is task
        if not visible:
            assert methods is None
            return {
                "resolved": bool(edits),
                "fixed": int(bool(edits)),
                "missing": 0,
                "preserved": len(KEEP),
                "fail_to_pass": 1,
                "pass_to_pass": len(KEEP),
            }
        assert methods == LABELS
        seen.append(bool(edits))
        return {"ok": reference_ok or not edits}

    monkeypatch.setattr(driver.Case, "load", lambda *args: task)
    monkeypatch.setattr(driver, "grade", judge)
    monkeypatch.setattr(driver, "public_methods", lambda *a: LABELS, raising=False)
    monkeypatch.setattr(driver, "resolve_image", lambda _: "img")
    monkeypatch.setattr(driver, "runtime_digest", lambda: "fake")
    folder = tmp_path / "calibration"
    options = driver.arguments(
        ["calibrate", "--case", name, "--data", str(tmp_path), "--output", str(folder)]
    )
    if reference_ok:
        assert await driver.run(options) == 0
        (result,) = json.loads((folder / "calibration.json").read_bytes())
        assert result["public"] and result["public_reference"]
        assert result["public_method_count"] == len(LABELS)
        assert len(result["public_methods_sha256"]) == 64
        manifest = json.loads((folder / "manifest.json").read_bytes())
        assert manifest["policy_version"] == "swe-verified-django-local-2"
    else:
        with pytest.raises(ValueError, match="校准失败"):
            await driver.run(options)
    assert seen == [False, True]
