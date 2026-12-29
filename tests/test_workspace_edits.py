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
