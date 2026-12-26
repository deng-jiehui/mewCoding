"""公开问题示例只用于离线诊断，不改正式验收。"""

import ast
import json

import pytest

from mewcode.evaluation.horizon import issue_examples as examples
from mewcode.evaluation.verified import pytest_results
from mewcode.evaluation.verified.cases import LONG, Case


@pytest.mark.parametrize("name", LONG)
def test_diagnostic_cases_are_separate_from_graded_tests(name):
    pin = LONG[name]
    record = {"FAIL_TO_PASS": '["target"]', "PASS_TO_PASS": '["legacy"]'}
    base = {path: b"# original\n" for path in pin.tests.split()}
    task = Case(name, pin, record, base.copy(), {})
    probe = examples.supplement(task)
    assert probe is not task
    assert task.record == record and task.keep == ["legacy"]
    assert probe.fix == [] and probe.keep
    assert probe.name == task.name and probe.pin == task.pin and task.base == base
    selected = json.loads(pytest_results.selection(probe, True))
    assert len(selected) == (12 if task.source == "sympy" else 1)
    for node, label in selected:
        path, symbol = node.split("::")
        assert probe.base[path].startswith(base[path])
        funcs = ast.parse(probe.base[path]).body
        assert any(isinstance(f, ast.FunctionDef) and f.name == symbol for f in funcs)
        assert label.startswith("test_public_") or "::test_public_" in label


@pytest.mark.parametrize("failure", ["invalid", "absent", "timeout", "failed"])
def test_a_probe_does_not_accept_incomplete_or_failed_execution(monkeypatch, failure):
    name, pin = next((k, v) for k, v in LONG.items() if "sphinx" in k)
    task = examples.supplement(Case(name, pin, {}, {pin.tests: b"\n"}, {}))
    label = task.keep[0]
    statuses = {} if failure == "absent" else {label: failure}
    monkeypatch.setattr(examples, "execute", lambda *a, **kw: (1, "log"))
    monkeypatch.setattr(pytest_results, "parse_report", lambda log: (statuses, ""))
    result = examples.inspect_patch(task, {}, "image")
    assert result["passed"] == 0 and result["total"] == 1
    assert result["checks"][label] == failure
    assert result["complete"] == (failure == "failed")


@pytest.mark.parametrize("bad", ["none", "missing", "tampered"])
def test_examples_table_and_replay_kept_separate_from_verified(
    tmp_path, monkeypatch, bad
):
    from mewcode.evaluation.horizon import study

    row = {"passed": 1, "total": 1, "complete": True}
    actual = {
        "task": {
            "base": {**row, "passed": 0},
            "reference": row,
            "batches": {"experiment": {**row, "complete": bad != "missing"}},
        }
    }
    item = {
        "kind": "examples",
        "archive": "probes.json",
        "batches": ["experiment"],
        "label": "公开示例",
    }
    (tmp_path / "experiment").mkdir()
    (tmp_path / "study.json").write_text(
        json.dumps({"schema": 1, "trials": [item]}), encoding="utf8"
    )
    document = {
        "schema": "public-issue-examples-1",
        "examples": {} if bad == "tampered" else actual,
    }
    (tmp_path / "probes.json").write_text(json.dumps(document), encoding="utf8")
    monkeypatch.setattr(examples, "run", lambda *args: actual)
    output = tmp_path / "report"
    assert study.build(tmp_path, output, long_data=tmp_path) == (bad == "none")
    html = (output / "report.html").read_text("utf8")
    assert "事后诊断" in html and "不计入正式得分" in html
    assert "目标修复总数" not in html
    assert "experiment" in html and "0 / 1" in html
    assert ("复判不一致" in html) == (bad != "none")


def test_regrade_once_per_archive_within_one_report(tmp_path, monkeypatch):
    from mewcode.evaluation.horizon import replay_verified as replay

    calls = []
    settings = dict.fromkeys((*replay._LOCKED, "endpoint_type", "connect_retries"), 1)
    monkeypatch.setattr(replay, "metadata", lambda _: settings)

    def measured(path, data):
        calls.append(path)
        return {"identical": True}

    monkeypatch.setattr(replay, "replay", measured)
    a, b, c = (tmp_path / n for n in "abc")
    for path in (a, b, c):
        path.mkdir()
    cache = {}
    replay.compare(a, b, tmp_path, cache=cache)
    replay.compare(b, c, tmp_path, cache=cache)
    assert calls == [a, b, c]
    replay.compare(a, c, tmp_path)
    assert calls == [a, b, c, a, c]


@pytest.mark.parametrize("bad", ["dup", "missing", "patch", "image", "root"])
def test_examples_validate_batch_before_execution(tmp_path, monkeypatch, bad):
    name, pin = next((k, v) for k, v in LONG.items() if "sphinx" in k)
    manifest = {"image": "original", "cases": {name: {}}}
    monkeypatch.setattr(examples, "metadata", lambda _: manifest)
    monkeypatch.setattr(
        examples, "resolve_image", lambda image: "other" if bad == "image" else image
    )
    monkeypatch.setattr(
        Case,
        "load",
        lambda *args: Case(name, pin, {}, {pin.tests: b""}, {}),
    )
    predictions = {"instance_id": name, "model_patch": ""}
    count = {"dup": 2, "missing": 0}.get(bad, 1)
    (tmp_path / "predictions.jsonl").write_text(
        (json.dumps(predictions) + "\n") * count, encoding="utf8"
    )
    if bad != "root":
        (tmp_path / name).mkdir()
        (tmp_path / name / "model.patch").write_text(
            "tampered" if bad == "patch" else "", encoding="utf8"
        )
    monkeypatch.setattr(
        examples,
        "inspect_patch",
        lambda *args: pytest.fail("无效批次不能进入容器"),
    )
    with pytest.raises((ValueError, FileNotFoundError)):
        examples.run(tmp_path, [tmp_path])
