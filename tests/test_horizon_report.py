"""同题同预算对照与历史产物复判契约。"""

import json
from copy import deepcopy

import pytest

from mewcode.evaluation.horizon.report import compare, read_batch, regrade
from mewcode.evaluation.horizon.scoring import final_verdict
from mewcode.evaluation.horizon.suite import select


def write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


def batch(path, *, passed=False, unavailable=False, case="inventory"):
    path.mkdir()
    project = select("dev", [case])[0]
    manifest = {
        "model": "fixture",
        "temperature": 0,
        "stage_calls": 10,
        "max_calls": 30,
        "worker_rounds": 1,
        "connect_retries": 0,
        "timeout": 90,
        "max_tokens": 900,
        "policy_version": "horizon-1",
        "group": "auto",
        "split": "dev",
        "image": "sha256:" + "a" * 64,
        "runtime_sha256": "0" * 64,
        "evaluator_sha256": "b" * 64,
        "endpoint_type": "local",
        "cases": {project.name: project.fingerprint},
    }
    write(path / "manifest.json", manifest)
    stages = []
    artifact = path / f"{case}-auto"
    artifact.mkdir()
    for i in range(1, 4):
        rows = [
            {
                "name": c.name,
                "passed": bool(passed or c.public or i == 1),
                "public": c.public,
            }
            for c in project.checks(i)
        ]
        stages.append(
            {
                "stage": i,
                "reason": "unavailable" if unavailable else "completed",
                "checks": None if unavailable else rows,
                "calls": [
                    {
                        "kind": "lead",
                        "number": i,
                        "status": "ConnectError" if unavailable else "stop",
                        "input_tokens": 1,
                        "output_tokens": 2,
                    }
                ],
                "elapsed": 1.25,
                "changed": ["app.py"],
                "coordination": {"mode": "parallel", "workers": []},
            }
        )
        write(artifact / f"files-{i}.json", project.files)
        if unavailable:
            break
    write(
        path / "results.json",
        [
            {
                "case_id": case,
                "group": "auto",
                "case_sha256": project.fingerprint,
                "artifact_path": artifact.name,
                "requests": len(stages),
                "stages": stages,
                **final_verdict(stages),
            }
        ],
    )
    return read_batch(path)


def test_paired_comparison_sums_and_separates_outage(tmp_path):
    left = batch(tmp_path / "before")
    right = batch(tmp_path / "after", passed=True)
    result = compare(left, right)
    assert result["before"]["accepted"] == 0
    assert result["after"]["accepted"] == 1
    assert result["before"]["delivered"] == 1
    assert result["after"]["delivered"] == 3
    assert result["after"]["hidden"] == result["after"]["hidden_total"]
    assert result["before"]["requests"] == 3
    assert result["after"]["input_tokens"] == 3
    assert result["after"]["output_tokens"] == 6
    assert result["after"]["elapsed"] == 3.75
    assert result["pairs"][0]["gained"] and not result["pairs"][0]["lost"]
    assert result["pairs"][0]["change"] == "win"
    outage = batch(tmp_path / "outage", unavailable=True)
    result = compare(left, outage)
    assert result["paired"] == 0
    assert result["before"]["requests"] == result["after"]["requests"] == 0
    assert result["unavailable"] == ["inventory"]
    assert result["attempts"] == {"before": 3, "after": 1}


def test_comparison_rejects_mismatches(tmp_path):
    left = batch(tmp_path / "before")
    for key in (
        "image",
        "cases",
        "model",
        "timeout",
        "max_calls",
        "worker_rounds",
        "connect_retries",
        "max_tokens",
        "stage_calls",
        "temperature",
        "split",
        "endpoint_type",
        "evaluator_sha256",
        "policy_version",
    ):
        right = deepcopy(left)
        right.manifest[key] = "different"
        with pytest.raises(ValueError, match=key):
            compare(left, right)
    right = deepcopy(left)
    right.manifest["runtime_sha256"] = "e" * 64
    assert compare(left, right)["paired"] == 1


def test_reject_tampered_or_incomplete_batch(tmp_path):
    batch(tmp_path / "one", passed=True)
    path = tmp_path / "one/results.json"
    rows = json.loads(path.read_text("utf-8"))
    for key, value in [
        ("accepted", False),
        ("case_sha256", "changed"),
        ("artifact_path", "../parent"),
        ("requests", 1),
        ("stages", rows[0]["stages"][:1]),
    ]:
        write(path, [{**rows[0], key: value}])
        with pytest.raises(ValueError):
            read_batch(path.parent)
    for items in ([], rows * 2):
        write(path, items)
        with pytest.raises(ValueError):
            read_batch(path.parent)


def test_regrade_requires_exact_source_set_and_detects_drift(tmp_path, monkeypatch):
    archive = batch(tmp_path / "run", passed=True)
    from mewcode.evaluation.horizon import report

    monkeypatch.setattr(report, "resolve_image", lambda image: image)

    def fail_hidden(files, checks, image):
        return [
            {"name": c.name, "public": c.public, "passed": c.public} for c in checks
        ]

    monkeypatch.setattr(report, "grade", fail_hidden)
    result = regrade(archive)
    assert not result["identical"]
    assert len(result["differences"]) == 3
    path = tmp_path / "run/inventory-auto/files-1.json"
    write(path, {"secret.py": "extra"})
    with pytest.raises(ValueError):
        regrade(archive)


def test_dashboard_has_all_stages_and_never_interpolates_markup(tmp_path):
    from mewcode.evaluation.horizon.dashboard import render

    before = batch(tmp_path / "a")
    after = batch(tmp_path / "b", passed=True)
    before.manifest["model"] = after.manifest["model"] = "<script>bad()</script>"
    report = compare(before, after)
    assert len(report["pairs"][0]["stages"]) == 3
    assert report["pairs"][0]["stages"][1]["before"]["hidden"] == 0
    assert report["after"]["workers_completed"] == 0
    page = render([report])
    assert "<script" not in page and "&lt;script&gt;" in page
    assert "inventory" in page and "第 3 轮" in page
    assert "新增通过" in page and "退化" in page
    assert "private" not in page and "tool_evidence" not in page


def test_report_command_exports_html_once(tmp_path):
    from mewcode.evaluation.horizon.report import main

    batch(tmp_path / "a")
    batch(tmp_path / "b", passed=True)
    target = tmp_path / "index.html"
    args = [
        str(tmp_path / "a"),
        "--compare",
        str(tmp_path / "b"),
        "--html",
        str(target),
    ]
    assert main(args) == 0
    assert target.read_text("utf-8").startswith("<!doctype html>")
    with pytest.raises(SystemExit):
        main(args)


def test_retention_tracks_previous_passes_only_within_the_same_project(tmp_path):
    from mewcode.evaluation.horizon.dashboard import render

    a, b = batch(tmp_path / "a"), batch(tmp_path / "b", passed=True)
    result = compare(a, b)
    stages = result["pairs"][0]["stages"]
    checks = select("dev", ["inventory"])[0]
    hidden = [case.name for case in checks.checks(1) if not case.public]
    assert stages[0]["after"]["previous_passed"] == 0
    assert sorted(stages[1]["before"]["regressed"]) == sorted(hidden)
    assert not stages[2]["before"]["regressed"]
    assert result["before"]["regressions"] == len(hidden)
    assert result["after"]["retained"] == len(checks.checks(1)) + len(checks.checks(2))
    assert result["after"]["retained"] == result["after"]["previous_passed"]
    assert result["outcomes"] == {"wins": 1, "ties": 0, "losses": 0}
    result["label"] = "证据 <对照>"
    page = render([result])
    assert "上轮通过" in page and "证据 &lt;对照&gt;" in page


def test_unavailable_pair_has_no_retention_denominator(tmp_path):
    result = compare(batch(tmp_path / "a", unavailable=True), batch(tmp_path / "b"))
    assert result["after"]["previous_passed"] == 0
    assert result["before"]["retained"] == 0
    assert not sum(result["outcomes"].values())


async def test_lead_keeps_learning_and_requests_without_workers(tmp_path, monkeypatch):
    from mewcode.evaluation.horizon import lead
    from mewcode.evaluation.horizon.freeze import evaluator_digest, runtime_digest
    from mewcode.evaluation.horizon.runner import POLICY

    auto = batch(tmp_path / "auto")
    auto.manifest.update(
        policy_version=POLICY,
        runtime_sha256=runtime_digest(),
        evaluator_sha256=evaluator_digest(),
    )
    write(auto.root / "manifest.json", auto.manifest)
    config = tmp_path / "config.yaml"
    config.write_text(
        "model: fixture\nprotocol: openai\napi_key: test\nbase_url: http://127.0.0.1/v1\n"
    )
    out = tmp_path / "lead"
    attempts = []

    async def trial(project, group, cfg, limits, directory, image, timeout, retries):
        assert cfg.collaboration.mode == "lead" and cfg.adaptive_learning
        assert cfg.max_iterations == 10 and cfg.max_tokens == 900
        assert cfg.collaboration.max_rounds == 1
        assert limits.total == 30 and limits.per_stage == 10
        assert timeout == 90 and not retries and group == "lead"
        attempts.append(project.name)
        row = deepcopy(auto.rows[project.name])
        row.update(group=group, artifact_path=f"{project.name}-{group}")
        for stage in row["stages"]:
            stage["coordination"]["mode"] = "solo"
        return row

    monkeypatch.setattr(lead, "trial", trial)
    monkeypatch.setattr(lead, "resolve_image", lambda x: x)
    with pytest.raises(ValueError):
        await lead.run(auto.root, config, out, 29)
    assert not out.exists() and not attempts
    assert await lead.run(auto.root, config, out, 30) == 1
    assert attempts == ["inventory"]
    control = read_batch(out)
    assert control.manifest["group"] == "lead"
    assert compare(control, auto)["before"]["parallel"] == 0
    control.manifest["runtime_sha256"] = "c" * 64
    with pytest.raises(ValueError):
        compare(control, auto)

    edited = deepcopy(control.rows["inventory"])
    edited["stages"][0]["calls"][0]["kind"] = "planner"
    write(out / "results.json", [edited])
    with pytest.raises(ValueError):
        read_batch(out)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("runtime_sha256", "0" * 64),
        ("evaluator_sha256", "0" * 64),
        ("endpoint_type", "remote"),
        ("temperature", 1),
        ("connect_retries", 10),
        ("policy_version", "old"),
        ("model", "unmatched"),
    ],
)
async def test_lead_rejects_unmatched_protocol_before_model(tmp_path, field, value):
    from mewcode.evaluation.horizon import lead
    from mewcode.evaluation.horizon.freeze import evaluator_digest, runtime_digest
    from mewcode.evaluation.horizon.runner import POLICY

    auto = batch(tmp_path / "auto")
    auto.manifest.update(
        policy_version=POLICY,
        runtime_sha256=runtime_digest(),
        evaluator_sha256=evaluator_digest(),
    )
    auto.manifest[field] = value
    write(auto.root / "manifest.json", auto.manifest)
    config = tmp_path / "config.yaml"
    config.write_text(
        "model: fixture\nprotocol: openai\napi_key: test\nbase_url: http://127.0.0.1/v1\n"
    )
    with pytest.raises(ValueError):
        await lead.run(auto.root, config, tmp_path / "lead", 30)
    assert not (tmp_path / "lead").exists()


def test_study_reuses_snapshots_and_never_hides_a_mismatch(tmp_path, monkeypatch):
    from mewcode.evaluation.horizon import study

    for name in ("base", "candidate", "lead"):
        batch(tmp_path / name, passed=name != "base")
    pairs = [
        {
            "kind": "coding",
            "label": label,
            "before": first,
            "after": "candidate",
            "note": "样本 <script>bad()</script>",
        }
        for first, label in (("base", "原版"), ("lead", "另组"))
    ]
    write(tmp_path / "study.json", {"schema": 1, "trials": pairs})
    calls = []

    def replay(archive, *, baseline):
        calls.append(archive.root.name)
        return {
            "identical": archive.root.name != "lead",
            "stages": 3,
            "initial": {"inventory": {"passed": 2, "changed_files": []}},
        }

    monkeypatch.setattr(study.report, "regrade", replay)
    monkeypatch.setattr(study, "evaluator_digest", lambda: "b" * 64)
    path = tmp_path / "output"
    assert not study.build(tmp_path, path)
    assert sorted(calls) == ["base", "candidate", "lead"]
    assert not json.loads((path / "verification.json").read_text("utf8"))["identical"]
    html = (path / "report.html").read_text("utf8")
    assert "复判不一致" in html and "<script>" not in html and "&lt;script&gt;" in html
    with pytest.raises(FileExistsError):
        study.build(tmp_path, path)


@pytest.mark.parametrize("bad", ["..", "base/other", "/tmp", "C:outside", ""])
def test_study_refuses_ambiguous_batch_directories(tmp_path, bad):
    from mewcode.evaluation.horizon import study

    data = {"kind": "coding", "before": bad, "after": "candidate", "label": "批次"}
    write(tmp_path / "study.json", {"schema": 1, "trials": [data]})
    with pytest.raises(ValueError):
        study.build(tmp_path, tmp_path / "report")


def test_table_appendices_escape_every_field():
    from mewcode.evaluation.horizon.dashboard import Table, render

    special = '<img src=x onerror="bad">'
    table = Table(special, "<em>外部说明", ("标题", special), [("数据", special)])
    html = render([], tables=[table])
    assert "<img" not in html and "<em>" not in html
    assert html.count("&lt;img") >= 3 and 'href="#table-1"' in html


def test_unchanged_code_is_not_counted_as_new_behavior(tmp_path, monkeypatch):
    from mewcode.evaluation.horizon import report

    original = batch(tmp_path / "original", passed=True)
    changed = batch(tmp_path / "changed", passed=True)
    task = select("dev", ["inventory"])[0]
    for row in (original.rows["inventory"], changed.rows["inventory"]):
        for stage in row["stages"]:
            stage["changed"] = []
    new_files = {**task.files, "app.py": "updated"}
    write(tmp_path / "changed/inventory-auto/files-3.json", new_files)
    changed.rows["inventory"]["stages"][2]["changed"] = ["app.py"]
    monkeypatch.setattr(report, "resolve_image", lambda image: image)

    def static(files, checks, image):
        return [
            {
                "name": c.name,
                "public": c.public,
                "passed": i != (1 if files == new_files else 0),
            }
            for i, c in enumerate(checks)
        ]

    monkeypatch.setattr(report, "grade", static)
    cache = {}
    a = report.regrade(original, baseline=cache)["initial"]["inventory"]
    b = report.regrade(changed, baseline=cache)["initial"]["inventory"]
    assert len(cache) == 1
    assert not a["changed_files"] and not a["gained"] and not a["lost"]
    assert b["changed_files"] == ["app.py"]
    assert b["gained"] == [task.checks(3)[0].name]
    assert b["lost"] == [task.checks(3)[1].name]
    assert a["passed"] == b["passed"] == len(task.checks(3)) - 1


def test_change_log_must_agree_with_file_snapshot(tmp_path, monkeypatch):
    from mewcode.evaluation.horizon import report

    data = batch(tmp_path / "batch", passed=True)
    monkeypatch.setattr(report, "resolve_image", lambda image: image)
    monkeypatch.setattr(
        report,
        "grade",
        lambda files, checks, image: [
            {"name": c.name, "public": c.public, "passed": True} for c in checks
        ],
    )
    data.rows["inventory"]["stages"][0]["changed"] = ["other.py"]
    result = report.regrade(data)
    assert not result["identical"] and result["differences"][0]["files_mismatch"]


@pytest.mark.parametrize(
    "key,value",
    [
        (
            "usage",
            {"input_tokens": 1, "output_tokens": 6, "cache_read_input_tokens": 0},
        ),
        ("elapsed", 0.1),
        ("number", True),
        ("seconds", -0.1),
    ],
)
def test_reject_inconsistent_costs(tmp_path, key, value):
    root = tmp_path / "tampered"
    run = batch(root)
    row = next(iter(run.rows.values()))
    target = row["stages"][0]["calls"][0] if key in {"number", "seconds"} else row
    target[key] = value
    write(root / "results.json", [row])
    with pytest.raises(ValueError):
        read_batch(root)


async def test_gateway_lead_matches_endpoint_and_obeys_same_cap(tmp_path, monkeypatch):
    from mewcode.evaluation.horizon import lead
    from mewcode.evaluation.horizon.freeze import evaluator_digest, runtime_digest
    from mewcode.evaluation.horizon.runner import POLICY

    auto = batch(tmp_path / "remote-auto")
    auto.manifest.update(
        policy_version=POLICY,
        endpoint_type="remote",
        runtime_sha256=runtime_digest(),
        evaluator_sha256=evaluator_digest(),
    )
    write(auto.root / "manifest.json", auto.manifest)
    config = tmp_path / "config.yaml"
    out = tmp_path / "lead"
    attempts = []

    async def trial(project, group, cfg, limits, *rest):
        assert limits.total == 30 and limits.per_stage == 10
        assert cfg.collaboration.mode == "lead" and cfg.adaptive_learning
        attempts.append(project.name)
        row = deepcopy(auto.rows[project.name])
        row.update(group=group, artifact_path=f"{project.name}-{group}")
        for stage in row["stages"]:
            stage["coordination"]["mode"] = "solo"
        return row

    monkeypatch.setattr(lead, "trial", trial)
    monkeypatch.setattr(lead, "resolve_image", lambda x: x)
    base = "model: fixture\nprotocol: openai\napi_key: test\nbase_url: "
    for url in ("http://localhost/v1", "http://example.org/v1"):
        config.write_text(base + url)
        with pytest.raises(ValueError):
            await lead.run(auto.root, config, out, 30, allow_remote=True)
    config.write_text(base + "https://example.org/v1")
    with pytest.raises(ValueError):
        await lead.run(auto.root, config, out, 30)
    assert not attempts and not out.exists()
    assert await lead.run(auto.root, config, out, 30, allow_remote=True) == 1
    assert attempts == ["inventory"]
    assert read_batch(out).manifest["endpoint_type"] == "remote"


def test_pool_independent_archives_keeps_case_weights_and_request_ids(
    tmp_path, monkeypatch
):
    from mewcode.evaluation.horizon import study

    trial = {
        "kind": "coding",
        "label": "分批同条件",
        "before": ["base-a", "base-b"],
        "after": ["new-a", "new-b"],
    }
    for label in trial["before"] + trial["after"]:
        project = "inventory" if label.endswith("a") else "routes"
        batch(tmp_path / label, case=project, passed=label.startswith("new"))
    calls = []

    def replay(archive, *, baseline):
        calls.append(archive.root.name)
        return {
            "identical": True,
            "initial": {
                key: {"passed": 2, "changed_files": []} for key in archive.rows
            },
        }

    monkeypatch.setattr(study.report, "regrade", replay)
    monkeypatch.setattr(study, "evaluator_digest", lambda: "b" * 64)
    write(tmp_path / "study.json", {"schema": 1, "trials": [trial]})
    out = tmp_path / "output"
    assert study.build(tmp_path, out)
    report = json.loads((out / "verification.json").read_text("utf-8"))["trials"][0][
        "result"
    ]
    assert report["paired"] == 2 and report["outcomes"]["wins"] == 2
    assert report["attempts"] == {"before": 6, "after": 6}
    assert report["after"]["passed"] == 17 + 22
    assert report["conditions"]["max_calls"] == 60
    assert report["pairs"][1]["initial"]["before"]["passed"] == 2
    assert set(calls) == {"base-a", "new-a", "base-b", "new-b"}
    assert all(
        read_batch(tmp_path / name).manifest["max_calls"] == 30 for name in calls
    )


@pytest.mark.parametrize(
    "bad", ["duplicate", "mixed", "unequal", "different", "inflated"]
)
def test_reject_unmatched_pooled_or_duplicate_arms(tmp_path, bad):
    from mewcode.evaluation.horizon import report

    a, b = [batch(tmp_path / key) for key in ("a", "b")]
    c, d = [batch(tmp_path / key, case="telemetry") for key in ("c", "d")]
    items = [(a, b), (c, d)]
    if bad == "duplicate":
        items[1] = (a, b)
    elif bad == "mixed":
        d.manifest["runtime_sha256"] = "2" * 64
    elif bad == "unequal":
        items[1] = (c, b)
    elif bad == "inflated":
        c.manifest["max_calls"] = d.manifest["max_calls"] = 400
    else:
        c.manifest["model"] = d.manifest["model"] = "another"
    with pytest.raises(ValueError):
        report.compare_series(items)
