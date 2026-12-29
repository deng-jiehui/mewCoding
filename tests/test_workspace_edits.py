import json

import pytest

from mewcode.training.workspace import load_cases, passes, prompt, recoveries, schema, step
from scripts.audit_workspace import audit, check_splits
from scripts.eval_workspace import rollout

SOURCE = "def f(x):\n    return x + 2\n"
FILES = {"b/c.py": SOURCE, "a/c.py": SOURCE}
CHECKS = {
    "a/c.py": {"name": "f", "tests": [[0, 4], [1, 5]]},
    "b/c.py": {"name": "f", "tests": [[0, 2], [1, 3]]},
}
CASE = dict(id="sample", group="trace", split="train", issue="fix a", files=FILES, checks=CHECKS)


def call(path, new="x + 4"):
    return (
        "<tool_call>\n<function=edit_file>\n"
        f"<parameter=path>\n{path}\n</parameter>\n"
        "<parameter=old_string>\nx + 2\n</parameter>\n"
        f"<parameter=new_string>\n{new}\n</parameter>\n</function>\n</tool_call>"
    )


class Tokenizer:
    def apply_chat_template(self, messages, **kwargs):
        return json.dumps([messages, kwargs], ensure_ascii=False)


def test_path_enum_uses_all_visible_paths_or_falls_back():
    assert schema(FILES, True)["function"]["parameters"]["properties"]["path"]["enum"] == sorted(FILES)
    assert "enum" not in schema(FILES, False)["function"]["parameters"]["properties"]["path"]
    files = {f"{i}/c.py": SOURCE for i in range(9)}
    assert schema(files, True) == schema(files, False)
    assert step(files, call("8/c.py"))[0] == "applied"
    rendered = prompt(Tokenizer(), CASE["issue"], FILES, True)
    assert all(path in rendered for path in FILES)
    assert "checks" not in rendered and "tests" not in rendered


@pytest.mark.parametrize("path", ["c.py", "../a/c.py", "/a/c.py", "a/../b/c.py", "new.py"])
def test_no_basename_guess_or_path_escape(path):
    assert step(FILES, call(path)) == ("wrong_path", FILES)
    with pytest.raises(ValueError):
        schema({"../c.py": SOURCE}, True)


def test_replay_and_regression_checks():
    assert not passes(FILES, CHECKS)
    result, updated = step(FILES, call("a/c.py"))
    assert result == "applied" and passes(updated, CHECKS)
    assert step(updated, call("a/c.py"))[0] == "rejected_edit"
    assert not passes(step(updated, call("b/c.py"))[1], CHECKS)
    assert passes(step(updated, call("b/c.py"))[1], dict.fromkeys(FILES, CHECKS["a/c.py"]))


@pytest.mark.parametrize("expr", ["x ** 2", "x / 0", "x // 0", "x >= 4", "f(x)", "x + 4\nprint(2)", "("])
def test_no_execution_or_partial_acceptance(expr):
    assert not passes({**FILES, "a/c.py": SOURCE.replace("x + 2", expr)}, CHECKS)


def test_training_gate_replays_both_turns_and_deduplicates():
    a = dict(status="wrong_path", text=call("c.py"), truncated=False)
    b = dict(status="applied", text=call("a/c.py"), truncated=False)
    row = dict(id="sample", turns=[a, b], passed=True)
    report = dict(arm="M0H0", split="train", sha256="hash", rows=[row])
    assert not audit([CASE], report, "hash")["eligible"]
    assert len(recoveries([CASE], report, "hash")) == 1
    twin = {**CASE, "id": "another"}
    double = dict(report, rows=[row, dict(row, id="another")])
    assert len(recoveries([CASE, twin], double, "hash")) == 1
    for change in (dict(split="dev"), dict(arm="M1H0"), dict(sha256="other")):
        with pytest.raises(ValueError):
            recoveries([CASE], dict(report, **change), "hash")
    b["text"] = call("b/c.py")
    assert not recoveries([CASE], report, "hash")


def test_fixture_split_isolation(tmp_path):
    path = tmp_path / "train"
    path.write_text(json.dumps(CASE))
    assert load_cases(path, "train") == [CASE]
    with pytest.raises(ValueError):
        load_cases(path, "dev")
    with pytest.raises(ValueError):
        check_splits([CASE], [dict(CASE, id="other", issue="other", split="dev")])


def test_second_turn_only_sees_tool_feedback(monkeypatch):
    prompts = []
    outputs = iter([call("c.py"), call("a/c.py")])

    def fake(model, tok, texts):
        prompts.extend(texts)
        for _ in texts:
            yield dict(text=next(outputs), truncated=False)

    monkeypatch.setattr("scripts.eval_workspace.generate", fake)
    result = rollout(None, Tokenizer(), [CASE], True)
    assert result[0]["passed"]
    assert "路径不在工作区" in prompts[1]
    assert "tests" not in prompts[1] and "checks" not in prompts[1]


def test_summary_rechecks_scores_and_fallbacks():
    from scripts.audit_workspace import summarize

    turns = [dict(text=call("c.py"), status="wrong_path", inputs=4, outputs=2, truncated=False),
             dict(text=call("a/c.py"), status="applied", inputs=6, outputs=2, truncated=False)]
    row = dict(id="sample", turns=turns, passed=True, fallback=False)
    panel = dict(split="dev", sha256="h", arm="M0H1", rows=[row])
    dev = [dict(CASE, split="dev")]
    counts = summarize(dev, panel, "h")["counts"]
    assert counts["rescued"] == 1 and counts["inputs"] == 10
    for bad in (dict(row, passed=False), dict(row, fallback=True)):
        with pytest.raises(ValueError):
            summarize(dev, dict(panel, rows=[bad]), "h")


def test_two_edits_require_opt_in_and_are_atomic():
    from mewcode.training.workspace import first_step

    pair = call("a/c.py") + "\n" + call("b/c.py")
    assert first_step(FILES, pair, allow_pair=False) == ("invalid_call", FILES)
    status, staged = first_step(FILES, pair, allow_pair=True)
    assert status == "applied_pair"
    assert passes(staged, dict.fromkeys(FILES, CHECKS["a/c.py"]))
    assert all(text == SOURCE for text in FILES.values())
    for second in (call("a/c.py"), call("../b/c.py"), call("c.py"),
                   call("b/c.py").replace("x + 2", "x + 5"), call("b/c.py", "x + 2"),
                   call("b/c.py") + "\n" + call("a/c.py"), call("b/c.py") + "tail"):
        rejected, after = first_step(FILES, call("a/c.py") + "\n" + second, allow_pair=True)
        assert rejected in ("wrong_path", "invalid_call", "rejected_edit")
        assert after == FILES


def test_batch_consumes_both_edit_slots(monkeypatch):
    outputs = [call("a/c.py") + "\n" + call("b/c.py")]
    def fake(model, tok, texts):
        for _ in texts:
            yield dict(text=outputs.pop(), truncated=False, inputs=20, outputs=12)

    monkeypatch.setattr("scripts.eval_workspace.generate", fake)
    dev = [dict(CASE, split="dev", checks=dict.fromkeys(FILES, CHECKS["a/c.py"]))]
    rows = rollout(None, Tokenizer(), dev, False, allow_pair=True)
    assert len(rows[0]["turns"]) == 1 and rows[0]["passed"]
    from scripts.audit_workspace import summarize
    panel = dict(split="dev", sha256="d", arm="M0HB", rows=rows)
    assert summarize(dev, panel, "d")["counts"]["applied_pair"] == 1
    rows[0]["turns"].append(rows[0]["turns"][0])
    with pytest.raises(ValueError, match="completion"):
        summarize(dev, panel, "d")


def test_paired_counts_discordant_tasks_only():
    from scripts.audit_workspace import paired

    dev = [dict(CASE, id=str(i), split="dev") for i in range(4)]
    def panel(model, solved):
        rows = []
        for item in dev:
            ok = item["id"] in solved
            action = dict(text=call("a/c.py") if ok else "DONE", inputs=80, outputs=4,
                          truncated=False, status="applied" if ok else "done")
            rows.append(dict(id=item["id"], turns=[action], passed=ok, fallback=False))
        return dict(arm=model, rows=rows, sha256="d", split="dev")

    base = panel("M0H0", {"0", "3"})
    other = panel("M1H0", {"3", "1"})
    both = paired(dev, "d", base, other)
    assert both["wins"] == ["1"] and both["losses"] == ["0"] and both["ties"] == 2
    assert both["exact_p"] == 1.0 and both["delta"] == 0
    assert paired(dev, "d", base, base)["exact_p"] is None
    worse = paired(dev, "d", base, panel("M1H0", set()))
    assert worse["exact_p"] == 0.5 and worse["delta"] == -0.5


def test_replay_uses_only_the_rejected_first_response():
    from scripts.audit_workspace import replay_pairs

    dev = [dict(CASE, split="dev", checks=dict.fromkeys(FILES, CHECKS["a/c.py"]))]
    pair = call("a/c.py") + "\n" + call("b/c.py")
    first = dict(text=pair, status="invalid_call", truncated=False, inputs=60, outputs=110)
    last = dict(text="DONE", status="done", truncated=False, inputs=180, outputs=2)
    row = dict(id=CASE["id"], turns=[first, last], passed=False, fallback=False)
    report = dict(arm="M0H0", split="dev", sha256="d", rows=[row])
    assert replay_pairs(dev, report, "d")["first_turn_pairs"] == [
        dict(id=CASE["id"], original=False, replayed=True)
    ]
    with pytest.raises(ValueError, match="serial"):
        replay_pairs(dev, dict(report, arm="M0HB"), "d")


def test_serial_budget_and_recovery_without_final_done(monkeypatch):
    from scripts.audit_workspace import summarize
    from scripts.eval_workspace import observation_branch

    case = dict(CASE, split="dev", checks=dict.fromkeys(FILES, CHECKS["a/c.py"]))
    a, b = call("a/c.py"), call("b/c.py")
    outputs = iter([a, b, a + "\n" + b, a, b])
    prompts = []

    def fake(model, tok, texts):
        for text in texts:
            prompts.append(json.loads(text)[0])
            yield dict(text=next(outputs), truncated=False, inputs=40, outputs=15)

    monkeypatch.setattr("scripts.eval_workspace.generate", fake)
    successful = rollout(None, Tokenizer(), [case], False)
    assert successful[0]["passed"]
    assert [t["status"] for t in successful[0]["turns"]] == ["applied", "applied"]
    rejected = rollout(None, Tokenizer(), [case], False)
    assert not rejected[0]["passed"]
    assert [t["status"] for t in rejected[0]["turns"]] == ["invalid_call", "applied"]
    for path in FILES:
        assert not passes(step(FILES, call(path))[1], case["checks"])
    assert observation_branch(None, Tokenizer(), [case], rejected, "HF") == rejected
    assert observation_branch(None, Tokenizer(), [case], successful, "HR") == successful
    recovered = observation_branch(None, Tokenizer(), [case], rejected, "HR")
    assert len(prompts) == 5 and len(prompts[-1]) == 6
    assert "初始" in prompts[-1][1]["content"] and "x + 4" not in prompts[-1][1]["content"]
    assert prompts[-1][2]["content"] == a + "\n" + b and prompts[-1][4]["content"] == a
    assert len(rejected[0]["turns"]) == 2 and recovered[0]["passed"]
    report = dict(arm="M0HR", split="dev", sha256="s", rows=recovered)
    counts = summarize([case], report, "s")["counts"]
    assert counts["extra_turns"] == 1 and counts["extra_outputs"] == 15
    with pytest.raises(ValueError, match="budget"):
        summarize([case], dict(report, arm="M0H0"), "s")


def test_refresh_exposes_updated_file_for_dependent_edit(monkeypatch):
    from scripts.eval_workspace import observation_branch

    case = dict(CASE, split="dev")
    first = call("a/c.py", "x + 3")
    dependent = call("a/c.py").replace("x + 2", "x + 3")
    assert step(FILES, dependent)[0] == "rejected_edit"
    observations = []

    def fake(model, tok, texts):
        for text in texts:
            messages = json.loads(text)[0]
            workspace = messages[1]["content"]
            observations.append(workspace)
            if len(messages) == 2:
                response = first
            elif "x + 3" in workspace:
                response = dependent
            else:
                response = call("a/c.py")
            yield dict(text=response, truncated=False, inputs=50, outputs=20)

    monkeypatch.setattr("scripts.eval_workspace.generate", fake)
    base = rollout(None, Tokenizer(), [case], False)
    refreshed = observation_branch(None, Tokenizer(), [case], base, "HF")
    assert not base[0]["passed"] and refreshed[0]["passed"]
    assert base[0]["turns"][0] == refreshed[0]["turns"][0]
    assert len(base[0]["turns"]) == len(refreshed[0]["turns"]) == 2
    assert observations[0] == observations[1]
    assert observations[2].count("x + 3") == observations[2].count("x + 2") == 1
    assert "当前内容" in observations[2] and "x + 4" not in observations[2]
    assert observation_branch(None, Tokenizer(), [case], base, "HR") == base


def test_recovery_never_overrides_done():
    from mewcode.training.workspace import recovery_eligible

    assert not recovery_eligible([dict(status="invalid_call"), dict(status="done")])
    assert not recovery_eligible([dict(status="applied"), dict(status="rejected_edit")])


def test_shared_prefix_cannot_be_resampled_or_extend_unaffected_tasks():
    from scripts.audit_workspace import verify_shared_turns

    def report(arm, *turns):
        return dict(arm=arm, sha256="same", rows=[dict(id="one", turns=list(turns))])

    applied = dict(status="applied", text="a")
    done = dict(status="done", text="DONE")
    rejected = dict(status="invalid_call", text="invalid")
    base = report("M0H0", applied, done)
    verify_shared_turns(base, report("M0HF", applied, applied))
    with pytest.raises(ValueError, match="shared turns"):
        verify_shared_turns(base, report("M0HF", dict(applied, text="other"), done))
    with pytest.raises(ValueError, match="shared turns"):
        verify_shared_turns(base, report("M0HR", applied, done, applied))
    failed = report("M0H0", rejected, applied)
    verify_shared_turns(failed, report("M0HR", rejected, applied, applied))
    with pytest.raises(ValueError, match="shared turns"):
        verify_shared_turns(failed, report("M0HR", rejected, done, applied))
    with pytest.raises(ValueError, match="shared turns"):
        verify_shared_turns(failed, report("M0HF", rejected, done))


def test_reused_baseline_checks_digest_split_and_replays_status(tmp_path):
    from scripts.eval_workspace import saved_serial

    dev = [dict(CASE, split="dev")]
    first = dict(status="applied", text=call("a/c.py"), outputs=42)
    done = dict(status="done", text="DONE", outputs=2)
    rows = [dict(id=CASE["id"], turns=[first, done], fallback=False, passed=True)]
    report = dict(arm="M0H0", sha256="digest", split="dev", rows=rows)
    path = tmp_path / "M0H0.json"
    path.write_text(json.dumps(report))
    assert saved_serial(tmp_path, "M0H0", "digest", dev) == rows
    for other in (dict(report, arm="M1H0"), dict(report, split="train"),
                  dict(report, sha256="wrong")):
        path.write_text(json.dumps(other))
        with pytest.raises(ValueError, match="matching serial"):
            saved_serial(tmp_path, "M0H0", "digest", dev)
    first["text"] = call("outside.py")
    path.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="replay"):
        saved_serial(tmp_path, "M0H0", "digest", dev)
