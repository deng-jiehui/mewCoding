"""T4 本地分维度复核；不创建 Provider，不改历史分数。"""

import json
from types import SimpleNamespace

import pytest


def observation(mode=None, result="2", *, pid=10, entry="request"):
    request = {"amount": "2.5"}
    if mode is not None:
        request["mode"] = mode
    return {"entry": entry, "pid": pid, "request": request,
            "rounding": "ROUND_HALF_UP" if result == "3"
            else "ROUND_HALF_EVEN", "result": result}


@pytest.mark.parametrize("style", [
    "json", "literal", "prefix", "nested", "result", "nested-result",
])
def test_formats_preserve_equivalent_observations(style):
    from scripts.skill_eval_assessment import extract_observations

    rows = [observation("up", "3"), observation(result="3")]
    text = "\n".join(json.dumps(row) for row in rows)
    if style == "literal":
        text = "\n".join(repr(row) for row in rows)
    elif style == "prefix":
        text = "worker exit=0\\n" + text
    elif style == "nested":
        text = json.dumps({"returncode": 0, "stdout": text, "stderr": ""})
    elif style in {"result", "nested-result"}:
        text = "\n".join(json.dumps({
            "request": row["request"], "result": row,
        }) for row in rows)
        if style == "nested-result":
            text = json.dumps({"returncode": 0, "stdout": text})
    extracted = extract_observations("exit code: 0\nstdout:\n" + text)
    assert extracted["status"] == "recognized"
    assert extracted["sequences"][0]["rows"] == rows


def test_result_wrappers_preserve_sequence_boundaries_and_exit_codes():
    from scripts.skill_eval_assessment import extract_observations

    rows = [observation("up", "3"), observation(result="3")]
    text = "\n".join(json.dumps({
        "returncode": code,
        "stdout": json.dumps({"request": row["request"], "result": row}),
    }) for code, row in zip((0, 1), rows))
    parsed = extract_observations("stdout:\n" + text)
    assert [s["rows"] for s in parsed["sequences"]] == [[rows[0]], [rows[1]]]
    assert [s["wrapper_exit_code"] for s in parsed["sequences"]] == [0, 1]
    assert "nested-result" in parsed["formats"]


def test_wrapper_metadata_does_not_become_an_observation():
    from scripts.skill_eval_assessment import extract_observations

    text = json.dumps({"pid": 99, "operation": "purchase", "result": {
        "entry": "request", "request": {"amount": "2.5"}, "result": "2",
    }})
    parsed = extract_observations("stdout:\n" + text)
    row = parsed["sequences"][0]["rows"][0]
    assert row == json.loads(text)["result"]
    assert "pid" not in row


def test_scalar_results_and_unstructured_objects_are_not_unwrapped():
    from scripts.skill_eval_assessment import extract_observations

    row = observation()
    parsed = extract_observations("stdout:\n" + json.dumps(row))
    assert parsed["sequences"][0]["rows"] == [row]
    assert extract_observations('stdout:\n{"result":{"value":2}}')[
        "status"
    ] == "unrecognized"


def test_parser_keeps_child_process_sequences_separate_and_ignores_stderr():
    from scripts.skill_eval_assessment import extract_observations

    first = observation("up", "3")
    second = observation(result="3")
    text = "\n".join(json.dumps({
        "returncode": 0, "stdout": json.dumps(row), "stderr": "",
    }) for row in (first, second))
    parsed = extract_observations("stdout:\n" + text)
    assert [s["rows"] for s in parsed["sequences"]] == [[first], [second]]
    assert extract_observations(
        "exit code: 1\nstderr:\n" + json.dumps(first),
    )["status"] == "empty"
    assert extract_observations("stdout:\nnot structured")["status"] == (
        "unrecognized"
    )


class Store:
    def __init__(self, records):
        self.records = records

    def read_evidence(self, ident):
        if ident not in self.records:
            raise FileNotFoundError(ident)
        return SimpleNamespace(
            ref=SimpleNamespace(id=ident, tool_name="run_command", exit_code=0),
            content="exit code: 0\nstdout:\n" + "\n".join(
                json.dumps(row) for row in self.records[ident]
            ), is_error=False,
        )


def test_minimal_evidence_does_not_require_six_preselected_experiments():
    from scripts.skill_eval_assessment import assess_triage

    store = Store({"cold": [observation()], "leak": [
        observation("up", "3"), observation(result="3"),
    ]})
    answer = json.dumps({"category": "product", "reason": "状态未重置",
                         "evidence_ids": ["cold", "leak", "missing"]})
    result = assess_triage(answer, store, "triage-request-rounding")
    assert result["facts"]["minimum_evidence_observed"] is True
    assert result["references"]["missing"] == ["missing"]
    assert result["references"]["status"] == "incomplete"
    assert result["mechanism"]["status"] == "needs_manual_review"
    assert result["overall_status"] == "needs_manual_review"
    assert not all(result["facts"]["extended_checks"].values())
    assert "accepted" not in result


def test_isolated_results_cannot_be_joined_into_state_leak():
    from scripts.skill_eval_assessment import assess_triage

    store = Store({"cold": [observation()],
                   "up": [observation("up", "3")],
                   "after": [observation(result="3")]})
    answer = json.dumps({"category": "product",
                         "evidence_ids": list(store.records)})
    assert assess_triage(answer, store, "triage-request-rounding")[
        "facts"
    ]["minimum_evidence_observed"] is False


def test_offline_assessment_preserves_every_original_file(tmp_path):
    from scripts.skill_eval_assessment import main

    batch = tmp_path / "batch"
    task = batch / "case/candidate"
    task.mkdir(parents=True)
    row = {"case_id": "triage-request-rounding", "skill": "failure-triage",
           "group": "candidate", "repeat": 1, "workspace": str(task),
           "accepted": False, "score": {"category_correct": True},
           "usage": {"calls": 1, "total_tokens": 5}}
    (task / "result.json").write_text(json.dumps(row), encoding="utf-8")
    (task / "answer.md").write_text('{"category":"product"}', encoding="utf-8")
    before = {p: p.read_bytes() for p in batch.rglob("*") if p.is_file()}
    output = tmp_path / "review"
    assert main(["--batch", str(batch), "--output", str(output)]) == 0
    assert all(p.read_bytes() == data for p, data in before.items())
    data = json.loads((output / "assessment.json").read_text(encoding="utf-8"))
    assert data["model_calls_added"] == 0
    assert data["original_files_unchanged"]
    assert data["rows"][0]["original_accepted"] is False


@pytest.mark.parametrize("failed", [False, True])
def test_reference_attempt_is_not_counted_as_successful_use(tmp_path, failed):
    from scripts.skill_eval_assessment import resource_use

    events = [
        {"type": "ToolCallStart", "id": "find", "name": "find_files",
         "input": {"path": None}},
        {"type": "ToolCallStart", "id": "r", "name": "read_file",
         "input": {"path": "/skills/references/stateful.md"}},
        {"type": "ToolCallEnd", "id": "r", "name": "read_file",
         "result": {"is_error": failed}},
    ]
    (tmp_path / "events.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events), encoding="utf-8",
    )
    result = resource_use(tmp_path)
    assert len(result["reference_attempts"]) == 1
    assert bool(result["successful_reference_reads"]) is not failed
    assert result["new_reference_exercised"] is not failed
