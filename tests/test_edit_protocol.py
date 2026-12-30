import pytest

from mewcode.permission.engine import PermissionEngine, Verdict
from mewcode.training.workspace import first_step, prompt, step
from scripts.eval_protocol import EndAfterCall, classify, diagnostic, structured
from scripts.eval_bfcl_protocol import decode, inputs


def call(path):
    return (
        "<tool_call>\n<function=edit_file>\n"
        f"<parameter=path>\n{path}\n</parameter>\n"
        "<parameter=old_string>\nx = 0\n</parameter>\n"
        "<parameter=new_string>\nx = 4\n</parameter>\n</function>\n</tool_call>"
    )


FILES = {"a.py": "x = 0\n", "b.py": "x = 0\n"}
PAIR = call("a.py") + "\n" + call("b.py")


def test_parse_is_distinct_from_serial_execution():
    assert [a["path"] for a in structured(PAIR)] == ["a.py", "b.py"]
    assert len(structured(call("a.py"))) == 1
    assert step(FILES, PAIR) == ("invalid_call", FILES)
    assert step(FILES, call("a.py"))[0] == "applied"
    for invalid in (PAIR + "extra", PAIR + "\n" + call("c.py"), "text " + PAIR,
                    PAIR.replace("edit_file", "unknown"), call("a.py")[:-2]):
        assert not structured(invalid)


def test_feedback_distinguishes_truncation_invalid_and_multiple():
    action = dict(status="invalid_call", text=PAIR, truncated=False)
    assert classify(action) == "multiple"
    message = diagnostic(action)
    assert "两个" in message and "仅剩一次" in message
    assert "a.py" not in message and "x = 4" not in message
    assert "长度上限" in diagnostic(dict(action, truncated=True, text=""))
    assert "格式无效" in diagnostic(dict(action, text="oops"))


def test_native_reply_links_results_to_every_call():
    class Tok:
        def apply_chat_template(self, messages, **kwargs):
            return messages

    messages = prompt(Tok(), "fix", FILES, False, (PAIR, "rejected"), native_calls=structured(PAIR))
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "tool", "tool"]
    assert [m["tool_call_id"] for m in messages[3:]] == [c["id"] for c in messages[2]["tool_calls"]]
    assert [m["content"] for m in messages[3:]] == ["rejected"] * 2


def test_per_edit_permission_denial_discards_staged_pair(monkeypatch):
    original = PermissionEngine.decide
    checked = []

    async def decide(self, tool, arguments, *args, **kwargs):
        path = arguments["path"]
        checked.append((tool.name, path))
        if tool.name == "edit_file" and path == "b.py":
            return Verdict("deny", "blocked in fixture")
        return await original(self, tool, arguments, *args, **kwargs)

    monkeypatch.setattr(PermissionEngine, "decide", decide)
    status, files = first_step(FILES, PAIR, allow_pair=True)
    assert status == "rejected_edit" and files == FILES
    assert checked == [("read_file", "a.py"), ("edit_file", "a.py"),
                       ("read_file", "b.py"), ("edit_file", "b.py")]
    checked.clear()
    for path in ("../b.py", "/b.py", "missing.py"):
        assert first_step(FILES, PAIR.replace("b.py", path), allow_pair=True) == ("wrong_path", FILES)
    assert not checked


def test_stop_requires_an_atomic_tag():
    class Tok:
        def encode(self, text, **kwargs):
            return [1, 2]

    with pytest.raises(ValueError, match="atomic"):
        EndAfterCall(Tok())


def test_bfcl_parser_retains_multiple_calls_and_rejects_trailing_content(tmp_path):
    schema = {"name": "f", "parameters": {"properties": {"x": {"type": "integer"}}}}
    text = "<tool_call>\n<function=f>\n<parameter=x>\n12\n</parameter>\n</function>\n</tool_call>"
    assert decode(text + "\n" + text, schema) == [{"f": {"x": 12}}] * 2
    assert not decode(text + "more", schema)
    assert not decode(text.replace("12", "x()"), schema)
    unknown = tmp_path / "file"
    unknown.write_text("{}")
    with pytest.raises(ValueError, match="Unexpected"):
        inputs(unknown, "parallel")


def test_training_accepts_replayed_prefix_recoveries_only():
    from copy import deepcopy

    from scripts.train_protocol import trajectories

    def action(text, status):
        return dict(text=text, status=status, outputs=64, inputs=400, truncated=False)

    cases, old, new = [], [], []
    for group in ("single", "cross"):
        files = {path: f"def {group}(x):\n    return x + 0\n" for path in FILES}
        checks = {path: dict(name=group, tests=[[1, 5 if group == "cross" or path == "a.py" else 1]])
                  for path in files}
        cases.append(dict(id=group, issue=group, group=group, split="train", files=files, checks=checks))
        a, b = [call(path).replace("x = ", "return x + ") for path in files]
        turns = [action(a, "applied"), action(b, "applied") if group == "cross" else action("DONE", "done")]
        new.append(dict(id=group, passed=True, turns=turns))
        old.append(dict(id=group, passed=False, turns=[action(a + "\n" + b, "invalid_call")] * 2)
                   if group == "cross" else deepcopy(new[-1]))
    base = dict(arm="M0H0", sha256="digest", split="train", rows=old)
    serial = dict(base, arm="M0HC", rows=new)
    assert len(trajectories(cases, "digest", base, serial)) == 2
    for bad in (dict(serial, split="dev"), dict(serial, sha256="other")):
        with pytest.raises(ValueError, match="training rollouts"):
            trajectories(cases, "digest", base, bad)
    old[1]["turns"][0]["text"] = b + "\n" + a
    with pytest.raises(ValueError, match="serial recovery"):
        trajectories(cases, "digest", base, serial)
    new[1]["passed"] = False
    with pytest.raises(ValueError, match="Score mismatch"):
        trajectories(cases, "digest", base, serial)


def test_offline_scoring_never_trusts_preparsed_calls():
    from scripts.score_bfcl_protocol import score

    case = dict(id="one", function=[{"name": "f"}])
    pred = dict(id="one", text="", calls=[{"f": {}}], truncated=True)
    with pytest.raises(ValueError, match="prediction"):
        score([case], [pred], [dict(id="one")], "simple_python", None, None, "local")


def test_constraint_only_changes_rows_at_tool_boundary():
    torch = pytest.importorskip("torch")

    class Tok:
        eos_token_id = 1

        def encode(self, text, **kwargs):
            return [2]

        def decode(self, ids, **kwargs):
            return "</tool_call>"

    scores = torch.tensor([[0.1, 0.2, 0.7], [0.1, 0.2, 0.7]])
    logits = EndAfterCall(Tok())(torch.tensor([[0, 2], [2, 0]]), scores.clone())
    assert logits[0].tolist() == [float("-inf"), 0.0, float("-inf")]
    assert torch.equal(logits[1], scores[1])
