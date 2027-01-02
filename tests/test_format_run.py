import json

import pytest

from scripts.own_eval import format_run as exp

VIEW = {"furl/a.py": "def add(a, b):\n    return a - b\n"}
FILES = {p: b.encode() for p, b in VIEW.items()}
NEW = "    return a + b\n"
OLD = "    return a - b\n"
RANGE = dict(path="furl/a.py", first=2, last=2, new_string=NEW)
TEXT = dict(path="furl/a.py", old_string=OLD, new_string=NEW)


def xml(fields):
    body = "".join(f"<parameter={k}>\n{v}\n</parameter>\n" for k, v in fields.items())
    return "<tool_call>\n<function=edit_file>\n" + body + "</function>\n</tool_call>"


def test_wire_equivalence_and_scope():
    for ranges, fields in ((True, RANGE), (False, TEXT)):
        def attempt(args, files=FILES):
            return exp.apply(files, VIEW, dict(text=xml(args), truncated=False), ranges)

        assert attempt(fields) == ("applied", None, {"furl/a.py": b"def add(a, b):\n    return a + b\n"})
        assert attempt(dict(fields, path="tests/x.py")) == ("wrong_path", None, FILES)
        assert attempt(dict(fields, new_string=OLD))[0] == "no_change"
        assert attempt(fields, {"furl/a.py": b"stale"})[0] == "rejected_edit"
        assert attempt(dict(fields, new_string="    import os\n"))[0] == "rejected_edit"


@pytest.mark.parametrize("text", [xml(RANGE) * 2, xml(dict(RANGE, first=0)), xml(dict(RANGE, last="1.2")),
                                  xml(dict(RANGE, old_string=OLD)), xml(TEXT),
                                  xml(RANGE).replace("</function>", "<parameter=path>\nx\n</parameter>\n</function>")])
def test_parser_rejects_malformed_or_wrong_schema(text):
    with pytest.raises(ValueError):
        exp.arguments(text, True)


def test_partial_never_enters_parser(monkeypatch):
    monkeypatch.setattr(exp, "arguments", lambda *_: pytest.fail("parsed a prefix"))
    action = dict(text="", truncated=True, partial=xml(TEXT).split(OLD)[0])
    assert exp.apply(FILES, VIEW, action, False) == ("truncated", "old_string", FILES)
    assert exp.apply(FILES, VIEW, dict(action, partial=xml(TEXT)), False) == ("truncated", "after_field", FILES)


def test_inventory_rejects_foreign_tests_or_flags():
    row = dict(FAIL_TO_PASS=["test.py::a"], PASS_TO_PASS=["test.py::b"])
    assert exp.inventory(row, "test.py") == b"test.py::a\ntest.py::b\n"
    for s in ["test.py::b", "test.py::a\n--help", "tests/test.py::a", "test.py::a\u2028-x"]:
        with pytest.raises(ValueError):
            exp.inventory(dict(row, FAIL_TO_PASS=[s]), "test.py")


@pytest.mark.parametrize("base,consistent,good,tokens,status", [
    (True, True, False, 900, "upstream_failed"), (True, False, True, 900, "suite_mismatch"),
    (False, True, True, 900, "baseline_mismatch"), (True, True, True, 1729, "overflow"),
    (True, True, True, 1728, "verified")])
def test_all_gates(monkeypatch, base, consistent, good, tokens, status):
    monkeypatch.setattr(exp, "fixtures", lambda *_: (FILES, {}, FILES))
    prompts = {k: dict(tokens=tokens if k == "range" else 900) for k in exp.ARMS}
    monkeypatch.setattr(exp, "render", lambda *_: (VIEW, {}, prompts))
    monkeypatch.setattr(exp, "grade", lambda *_: dict(baseline=base, consistent=consistent))
    item = exp.preflight(None, 0, dict(problem_statement="add"), [{}], None, [dict(ok=good)])
    assert item["status"] == status


def test_resume_and_unverified_pair(tmp_path, monkeypatch):
    prompts = {k: dict(tokens=100, sha=exp.digest(k)) for k in exp.ARMS}
    monkeypatch.setattr(exp, "fixtures", lambda *_: (FILES, {"test.py": b"private"}, FILES))
    monkeypatch.setattr(exp, "render", lambda *_: (VIEW, dict(zip(exp.ARMS, exp.ARMS)), prompts))
    baseline = dict(consistent=True, verified_success=False, p2p=2, n_keep=2, extra_failed=0)
    item = dict(index=8, prompts=prompts, base=baseline)
    for arm in exp.ARMS:
        action = dict(seed=42, prompt=prompts[arm], inputs=100, outputs=90, seconds=1,
                      truncated=False, text=xml(RANGE if arm.startswith("range") else TEXT))
        (tmp_path / f"{arm}.json").write_text(json.dumps(action))
    calls = []

    def grade(row, files, *args):
        assert files["test.py"] == b"private"
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError
        return dict(baseline, verified_success=True)

    monkeypatch.setattr(exp, "grade", grade)
    args = (None, dict(problem_statement="add"), item, {}, None, None, tmp_path)
    result = exp.collect(*args)
    assert result == exp.collect(*args) and len(calls) == 4
    summary = exp.summarize([{}] * 16, [result])
    assert summary["frozen"] == 16 and summary["evaluated"] == 1
    assert summary["pairs"]["text_to_range"]["n"] == 0
    assert summary["arms"]["text"]["unverified"] == 1
    assert summary["arms"]["range"]["repaired"] == 1
    (tmp_path / "range.json").write_text((tmp_path / "text.json").read_text())
    with pytest.raises(ValueError, match="Checkpoint"):
        exp.collect(*args)


def test_alias_and_issue_overlap():
    from scripts.own_eval.format_audit import overlaps

    task = dict(instance_id="t", repo="x__A-b.abcdef01", image_name="first", issue_sha256="1")
    previous = dict(instance_id="d", repo="y__bc.def12345", image_name="second", issue_sha256="2")
    assert overlaps([task], [previous])["repo"] == [1, 1, 0]
    with pytest.raises(ValueError, match="alias"):
        overlaps([task], [dict(previous, repo="y__ab.def12345")])
    with pytest.raises(ValueError, match="issue_sha256"):
        overlaps([task], [dict(previous, issue_sha256="1")])
