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


def body_action(value):
    return dict(text=("<tool_call>\n<function=replace_body>\n<parameter=body>\n" + value
                      + "\n</parameter>\n</function>\n</tool_call>"),
                inputs=111, outputs=45, compact=True, truncated=False, seconds=1)


def test_compact_binding_tracks_current_body_and_never_changes_other_source():
    source = "import re\n" + SOURCE.replace("\n    s =", '\n    """Preserve me."""\n    s =')
    binding = pilot.Body.bind(pilot.FILE, source, pilot.HEADER)
    assert binding.prefix.endswith('"""Preserve me."""\n')
    new = "s = re.sub('a', 'z', camel)\nreturn s.lower()"
    status, updated = pilot.apply(source, body_action(new), binding)
    assert status == "applied"
    assert updated == binding.prefix + "    s = re.sub('a', 'z', camel)\n    return s.lower()\n"
    second = body_action(source[len(binding.prefix):])
    assert pilot.apply(updated, second, binding) == ("applied", source)
    assert pilot.apply(updated, dict(second, text="DONE"), binding) == ("done", updated)
    assert not binding.translate("changed prefix\n"+source, second["text"])
    with pytest.raises(ValueError):
        pilot.Body.bind(pilot.FILE, source+"\nother = 1\n", pilot.HEADER)


def test_compact_protocol_rejects_nonlocal_actions_and_unfinished_prefixes():
    source = SOURCE.replace("\n    s =", '\n    """Preserve."""\n    s =')
    binding = pilot.Body.bind(pilot.FILE, source, pilot.HEADER)
    ok = body_action("return camel.lower()")
    for action in (body_action(" "), edit("a", "z"), dict(ok, text=ok["text"]*2),
                   dict(ok, text=ok["text"].replace("body>", "path>")),
                   dict(ok, text="", truncated=True, partial=ok["text"], outputs=320)):
        assert pilot.apply(source, action, binding) == ("invalid_call", source)


def test_compact_scoring_uses_status_control_and_checks_protocol(tmp_path, monkeypatch):
    source = SOURCE.replace("\n    s =", '\n    """Preserve."""\n    s =')
    monkeypatch.setattr(pilot, "load", lambda _: ("issue", {pilot.FILE: source}))
    monkeypatch.setattr(pilot, "regressions", lambda _: [("regression", "held")])
    monkeypatch.setattr(pilot, "check", lambda text, cases: [] if "'z'" in text else [("a", "z", "a")])
    failed = dict(body_action(""), text="", partial="DO NOT APPLY", truncated=True, outputs=320)
    accepted = body_action("s = re.sub('a', 'z', camel)\nreturn s.lower()")
    for model in pilot.MODELS:
        pilot.write(tmp_path/f"{model}-first.json", failed)
        for arm in pilot.ARMS:
            note = pilot.FEEDBACK["invalid_call"] + (pilot.feedback(source) if arm == "feedback" else "")
            pilot.write(tmp_path/f"{model}-{arm}.json",
                        dict(observation=note, action=accepted if arm == "feedback" else failed))
    reports = pilot.score(None, tmp_path, compact=True)
    assert reports["M0-feedback"]["truncated"] == [True, False]
    assert reports["M0-feedback"]["recovered"] and reports["M0-feedback"]["changed"]
    assert not reports["R8-status"]["changed"]
    with pytest.raises(ValueError, match="protocol"):
        pilot.score(None, tmp_path)


def test_unfinished_output_is_only_retained_separately_when_requested():
    torch = pytest.importorskip("torch")

    class Batch(dict):
        def to(self, device):
            return self

        __getattr__ = dict.__getitem__

    class Tok:
        eos_token_id = 1
        pad_token_id = 0

        def __call__(self, texts, **kwargs):
            return Batch(input_ids=torch.tensor([[7]]), attention_mask=torch.tensor([[1]]))

        def decode(self, ids, **kwargs):
            return "unfinished"

    class Model:
        device = "cpu"

        def generate(self, **kwargs):
            return torch.tensor([[7, 8, 9]])

    for record in (True, False):
        action, = pilot.generate(Model(), Tok(), ["issue"], max_new_tokens=2, record_truncated=record)
        assert action["truncated"] and not action["text"]
        assert action.get("partial") == ("unfinished" if record else None)
