import base64
import io
import json
from pathlib import Path
import zlib

import pytest

from scripts.smith_vm.pack import Archive
from scripts.smith_vm.score import decode, grade


def test_fixture_requires_exact_outcome_sets():
    cases = {"FAIL_TO_PASS": ["f"], "PASS_TO_PASS": ["keep"]}
    baseline = {"f": "failed", "keep": "passed"}
    assert grade(cases, dict(outcomes=baseline, exit=1))["baseline"]
    assert grade(cases, dict(outcomes=dict(baseline, f="passed"), exit=0))["success"]
    for code, outcomes in [(0, {}), (0, baseline), (1, dict(baseline, keep="skipped")),
                           (1, dict(baseline, extra="failed")), (2, baseline)]:
        r = grade(cases, dict(outcomes=outcomes, exit=code))
        assert not r["baseline"] and not r["success"] and not r["confirmed_failure"]


def test_require_single_complete_guest_frame():
    def frame(value):
        return b"MEW_FRAME "+base64.b64encode(zlib.compress(json.dumps(value).encode()))+b"\n"

    start = b"MEW_GUEST_OK\n"
    ok = frame({"isolated": True})
    assert decode(start+ok)["isolated"]
    for log in (start, ok, start+ok+ok, start+frame({"isolated": False}), start+frame("x"*(5 << 20))):
        with pytest.raises(ValueError):
            decode(log)


def test_archive_rejects_path_aliases_and_duplicates():
    a = Archive(io.BytesIO())
    a.add("testbed/foo.py")
    for path in ("testbed/foo.py", "/etc/passwd", "testbed/../foo", "a//b", ".", "a\0b"):
        with pytest.raises(ValueError):
            a.add(path)


def test_replay_uses_acknowledged_edits_and_same_test_command(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1]/"scripts/smith_vm"))
    from stage import snapshots, restore

    def edit(old, new):
        args = dict(command="str_replace", path="/testbed/a.py", old_str=old, new_str=new)
        body = "".join(f"<parameter={k}>{v}</parameter>" for k, v in args.items())
        return [dict(role="assistant", content=f"<function=str_replace_editor>{body}</function>"),
                dict(role="user", content="OBSERVATION:\nThe file /testbed/a.py has been edited.")]

    def check(cmd, result):
        return [dict(role="assistant", content=f"<function=bash><parameter=command>{cmd}</parameter></function>"),
                dict(role="user", content="OBSERVATION:\n"+result)]

    files = {"a.py": b"first"}
    restore(files, {"a.py": b"unseen", "tests/t.py": b"check"})
    assert files == {"a.py": b"first", "tests/t.py": b"check"}
    with pytest.raises(ValueError):
        restore(files, {"tests/t.py": b"changed"})
    history = edit("first", "second")+check("pytest -q", "1 failed")+edit("second", "third")
    complete = history+check("pytest -q", "1 passed")
    assert snapshots(complete, files, "a.py")[:2] == (b"second", b"third")
    with pytest.raises(ValueError):
        snapshots(history+check("pytest other", "1 passed"), files, "a.py")
    with pytest.raises(ValueError):
        snapshots(complete, {"a.py": b"first first"}, "a.py")
