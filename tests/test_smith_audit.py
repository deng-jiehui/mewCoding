import json
from types import SimpleNamespace

import pytest

from scripts.audit_smith_body import unwrap
from scripts.audit_smith_traces import checked, event, indicators
from scripts.gym_body import Body
from scripts.smith_feedback import apply


def task():
    source = "def f(a):\n    return a\n"
    return SimpleNamespace(original=source, binding=Body.bind("demo.py", source, "def f(a):",
                                                             require_docstring=False))


def action(value):
    command = ("<tool_call>\n<function=replace_body>\n<parameter=body>\n"+value+
               "\n</parameter>\n</function>\n</tool_call>")
    return dict(text=command, truncated=False, outputs=40)


def test_exact_repeated_header_reuses_original_edit_policy():
    t = task()
    raw = action("def f(a):\n    return 1")
    candidate = unwrap(t, raw)
    assert candidate["outputs"] == raw["outputs"]
    assert apply(t, t.original, candidate, "body") == ("applied", "def f(a):\n    return 1\n")
    assert apply(t, t.original, raw, "body")[1].count("def f(") == 2
    for rejected in (dict(raw, truncated=True), dict(raw, text=raw["text"]*2)):
        assert unwrap(t, rejected) == rejected


@pytest.mark.parametrize("body", [
    "return 1", "def other(a):\n    return 1", "def f(b):\n    return 1",
    "def f(a):\n    return 1\ng()", "def f(a):\n    def g():\n        return 2",
    "def f(a):\n    return 1\n    ```", "@decorator\ndef f(a):\n    return 1",
])
def test_unrelated_or_invalid_wrappers_unchanged(body):
    row = action(body)
    assert unwrap(task(), row) == row


def change(path, *, miss=False):
    command = ("<function=str_replace_editor>\n<parameter=command>str_replace</parameter>\n"
               f"<parameter=path>{path}</parameter>\n<parameter=old_str>x</parameter>\n"
               "<parameter=new_str>y</parameter>\n</function>")
    msg = "No replacement" if miss else f"The file {path} has been edited."
    return [dict(role="assistant", content=command), dict(role="user", content="OBSERVATION:\n"+msg)]


def report(summary, command="pytest -q"):
    fn = dict(name="bash", arguments=json.dumps(dict(command=command)))
    return [dict(role="assistant", tool_calls=[dict(id="a", function=fn)]),
            dict(role="tool", tool_call_ids=["a"], content=[dict(type="text", text="OBSERVATION:\n"+summary)])]


def test_only_linked_check_pairs_with_same_path_replacement():
    a = change("pkg/mod.py")
    failed, passed = report("1 failed, 2 passed"), report("3 passed")
    assert "pytest_pair" not in indicators(a+failed+passed)
    assert "pytest_pair" not in indicators(a+failed+change("other.py")+passed)
    assert "pytest_pair" not in indicators(a+failed+a+report("1 passed", "pytest other"))
    assert "pytest_pair" not in indicators(a+failed+a+failed+passed)
    assert "pair_without_test_edit" in indicators(a+failed+a+passed)
    flags = indicators(a+failed+a+change("tests/helper.py")+passed)
    assert "pytest_pair" in flags and "pair_without_test_edit" not in flags
    assert "recovered_match" in indicators(change("pkg/mod.py", miss=True)+a)
    assert "recovered_match" not in indicators(change("other.py", miss=True)+a)


def test_ignore_unlinked_and_ambiguous_observations(tmp_path):
    a, b = report("4 passed")
    assert event(a, dict(b, tool_call_ids=["other"])) is None
    assert event(*report("1 passed", "echo pytest")) is None
    a, b = change("foo.py")
    assert event(a, dict(b, content=b["content"].replace("foo.py", "other.py"))) is None
    assert event(dict(a, content=a["content"]*2), b) is None
    f = tmp_path/"wrong"
    f.write_bytes(b"wrong snapshot")
    with pytest.raises(ValueError):
        checked(f, "0"*64)
