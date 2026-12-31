import pytest

from scripts import own_repair_preflight as probe


def test_deterministic_issues_without_replacement(monkeypatch):
    monkeypatch.setattr(probe, "TRAIN_REPOS", ("org__new.123",))
    panel = dict(candidates=[], development=[])
    rows = [dict(repo="swesmith/org__new.123", instance_id=f"org__new.123.func_basic__{i}",
                 problem_statement=f"Issue {i}", image_name="img") for i in range(6)]
    selected = probe.select(rows, panel)
    assert len(selected) == 4 and selected == probe.select(rows[::-1], panel)
    blocked = dict(repo="org__unrelated.123", issue_sha256=selected[0]["issue_sha256"], image_name="held")
    with pytest.raises(ValueError, match="Duplicate"):
        probe.select(rows, dict(panel, development=[blocked]))
    with pytest.raises(ValueError, match="Overlapping"):
        probe.select(rows, dict(panel, development=[dict(blocked, repo="other__N-e_w.abc")]))
    with pytest.raises(ValueError, match="Incomplete"):
        probe.select(rows[:3], panel)


def test_resolve_only_visible_complete_unique_lines():
    path = "src/a.py"
    view = {path: "two\nthree\n"}
    full = {path: "one\ntwo\nthree\nfour\n"}
    assert probe.resolve_span(view, full, {path}, 1, 2, "new\n") == (path, view[path], "new\n")
    for lo, hi in [(True, 2), (0, 1), (1, 3), (2, 1)]:
        with pytest.raises(ValueError):
            probe.resolve_span(view, full, {path}, lo, hi, "new")
    for source, permitted in [("before"+view[path], {path}), (full[path], {"other.py"}),
                              (view[path]*2, {path}), ("changed", {path}),
                              ("two\n"+view[path], {path})]:
        with pytest.raises(ValueError):
            probe.resolve_span(view, {path: source}, permitted, 1, 1, "new")
    with pytest.raises(ValueError):
        probe.resolve_span({**view, "backup.py": view[path]}, full, {path}, 1, 1, "new")


def test_capacity_includes_output_stop_and_keeps_unsupported_rows():
    class Tokens:
        eos_token_id = -1

        def apply_chat_template(self, messages, **kwargs):
            return "|".join(m["content"] for m in messages)

        def encode(self, text, *, add_special_tokens):
            assert not add_special_tokens
            return text.split()

        def __call__(self, text):
            return {"input_ids": self.encode(text, add_special_tokens=False)}

    tok = Tokens()
    result = probe.capacity(tok, "hello", {"src/file.py": "hello\n"})
    assert result["native"]["fits"] and result["span"]["fits"]
    native = probe.call("src/file.py", "hello\n", "hello\n# capacity probe\n")
    assert result["native"]["outputs"] == len(native.split()) + 1
    assert result["inputs"]["H1"] > result["inputs"]["H0"]
    result = probe.capacity(tok, "x "*1900, {"a.py": "no trailing newline"})
    assert result["fixture"] == "unsupported" and "first" in result["overflow"]
