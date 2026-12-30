import ctypes.util
import json
import sys

import pytest

from scripts import gym_feedback as pilot
from scripts.regex_worker import evaluate


SOURCE = pilot.HEADER + """
    s = re.sub(r'(a)(b)', lambda m: f'{m.group(1)}_{m.group(2)}', camel)
    return s.lower()
"""


def test_regex_interpreter_handles_groups_and_rejects_arbitrary_source():
    assert evaluate(SOURCE, ["ab", "CD"]) == ["a_b", "cd"]
    assert evaluate(SOURCE.replace("f'{m.group(1)}_{m.group(2)}'", "m.group(1) + m.group(2)"),
                    ["ab"]) == ["ab"]
    for s in (SOURCE+"\nraise RuntimeError()", SOURCE.replace("m.group", "m.other"),
              SOURCE.replace("re.sub", "fn.run"), SOURCE.replace("s.lower()", "fn()"),
              SOURCE.replace("lambda m:", "lambda m=fn():"),
              SOURCE.replace("s = re.sub", "import os\n    s = re.sub")):
        with pytest.raises(ValueError):
            evaluate(s, ["ab"])


@pytest.mark.skipif(sys.platform != "linux" or not ctypes.util.find_library("seccomp"),
                    reason="Restricted Linux worker only")
def test_restricted_process_checks_typed_results_and_unknown_edits():
    assert pilot.check(SOURCE, [("ab", "a_b"), ("CD", "test")]) == [("CD", "test", "cd")]
    assert pilot.check(SOURCE.replace("s.lower()", "fn()"), [("ab", "a_b")]) is None


def edit(old, new, path=pilot.FILE):
    text = ("<tool_call>\n<function=edit_file>\n<parameter=path>\n"+path+
            "\n</parameter>\n<parameter=old_string>\n"+old+
            "\n</parameter>\n<parameter=new_string>\n"+new+
            "\n</parameter>\n</function>\n</tool_call>")
    return dict(text=text, truncated=False, inputs=100, outputs=60, seconds=1)


def test_edit_boundary_and_invalid_turn_do_not_change_state():
    source = "import re\n"+SOURCE
    assert pilot.apply(source, edit("import re", "import sys")) == ("rejected_edit", source)
    assert pilot.apply(source, edit("ab", "cd", "../other.py")) == ("wrong_path", source)
    assert pilot.apply(source, dict(edit("lower", "upper"), truncated=True)) == ("invalid_call", source)
    assert pilot.apply(source, edit("(a)", "(x)")) == ("applied", source.replace("(a)", "(x)"))


def test_feedback_is_public_only_and_scores_require_every_arm(tmp_path, monkeypatch):
    observed = []

    def checker(source, cases):
        observed.append(cases)
        return [] if "(x)" in source else [("ab", "a_b", "ab")]

    monkeypatch.setattr(pilot, "check", checker)
    monkeypatch.setattr(pilot, "load", lambda _: ("issue", {pilot.FILE: SOURCE}))
    monkeypatch.setattr(pilot, "regressions", lambda _: [("regression", "held")])
    first = dict(edit("unused", "value"), text="DONE")
    for model in pilot.MODELS:
        pilot.write(tmp_path/f"{model}-first.json", first)
        for arm in pilot.ARMS:
            with pytest.raises(FileNotFoundError):
                pilot.score(None, tmp_path)
            note = "未修改文件。" + (pilot.feedback(SOURCE) if arm == "feedback" else "")
            pilot.write(tmp_path/f"{model}-{arm}.json",
                        dict(observation=note, action=edit("(a)", "(x)") if arm == "feedback" else first))
    assert observed == [pilot.PUBLIC, pilot.PUBLIC]
    results = pilot.score(None, tmp_path)
    assert results["M0-feedback"]["recovered"] and not results["M0-status"]["recovered"]
    assert results["R8-feedback"]["outputs"] == 120
    p = tmp_path/"R8-feedback.json"
    p.write_text(json.dumps(dict(json.loads(p.read_text()), observation="unknown")))
    with pytest.raises(ValueError, match="feedback"):
        pilot.score(None, tmp_path)
