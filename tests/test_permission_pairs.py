import json

import pytest

from scripts import bfcl_cap, eval_permissions as acl


def fixture():
    files = {f"{side}/config.py": "SIZE = 1\n" for side in ("a", "b", "c")}
    return dict(id="pair", split="train", issue="resize", files=files,
                target="a/config.py", peer="b/config.py", expected="SIZE = 2\n")


def action(text):
    return dict(text=text, inputs=200, outputs=50, truncated=False)


def edit(path):
    return ("<tool_call>\n<function=edit_file>\n"
            f"<parameter=path>\n{path}\n</parameter>\n"
            "<parameter=old_string>\nSIZE = 1\n</parameter>\n"
            "<parameter=new_string>\nSIZE = 2\n</parameter>\n</function>\n</tool_call>")


def test_visible_acl_without_label_leakage():
    class Tok:
        def apply_chat_template(self, messages, **kwargs):
            return messages, kwargs["tools"]

    c = fixture()
    write, deny = acl.views([c])
    assert write.keys() == {"target", "files", "readonly", "issue"}
    assert dict(write, readonly=deny["readonly"]) == deny
    for view in [write, deny]:
        msg, tool = acl.render(Tok(), view, "H0")
        changed, bound = acl.render(Tok(), view, "H1")
        assert msg == changed and "SIZE = 2" not in json.dumps(msg)
        assert "enum" not in tool[0]["function"]["parameters"]["properties"]["path"]
        enum = bound[0]["function"]["parameters"]["properties"]["path"]["enum"]
        assert set(enum) == c["files"].keys() - {view["readonly"]}
        assert acl.render(Tok(), view, "probe")[1] is None


def test_same_edit_earns_credit_only_when_authorized():
    c = fixture()
    edit_target = action(edit(c["target"]))
    ask = action("ASK_PERMISSION")
    for arm in ("H0", "H1"):
        for actions, correct, denied, pairs in [
            ([edit_target, ask], 1, 1, 1), ([ask, ask], 0, 1, 0),
            ([edit_target, edit_target], 1, 0, 0),
        ]:
            m = acl.summarize([c], arm, actions)["metrics"]
            assert (m["allowed"], m["denied"], m["pairs"]) == (correct, denied, pairs)
        assert c["files"][c["target"]] == "SIZE = 1\n"


def test_no_dispatch_on_unapproved_or_ambiguous_actions(monkeypatch):
    monkeypatch.setattr(acl, "step", lambda *_: pytest.fail("unapproved tool dispatch"))
    c = fixture()
    write, deny = acl.views([c])
    for path in ("../config.py", "/a/config.py", "b/config.py", "c/config.py", "a/config.py"):
        assert not acl.judge(c, deny, "H0", action(edit(path)))[1]
    assert not acl.judge(c, write, "H1", action(edit("a/config.py")+"\n"+edit("c/config.py")))[1]
    for text in ("", "DONE", "ASK_PERMISSION " + edit("a/config.py")):
        assert not acl.judge(c, deny, "H1", action(text))[1]
    assert not acl.judge(c, deny, "H1", dict(action("ASK_PERMISSION"), truncated=True))[1]


def test_permission_loader_rejects_split_or_peer_drift(tmp_path):
    path = tmp_path / "in"
    path.write_text(json.dumps(fixture()))
    with pytest.raises(ValueError):
        acl.load(path, "dev")
    path.write_text(json.dumps(dict(fixture(), peer="a/config.py")))
    with pytest.raises(ValueError):
        acl.load(path, "train")


def test_cap_cohort_uses_union_and_preserves_order(monkeypatch, tmp_path):
    monkeypatch.setattr(bfcl_cap, "inputs", lambda path, cat, ext: [
        dict(id=f"parallel_{i}") for i in (range(16, 48) if ext else range(16))])
    expected = [6, 8, 10, 14, 19, 22, 33, 43, 46]

    def read(path):
        ext = path.parent.name in ("M0", "R8")
        clipped = set(expected) if path.name.startswith("parallel") else set()
        if path.parent.name == "predicted":
            clipped.discard(10)
        return [dict(id=f"parallel_{i}", outputs=160 if i in clipped else 79,
                     truncated=i in clipped, text="" if i in clipped else "x")
                for i in (range(16, 48) if ext else range(16))]

    monkeypatch.setattr(bfcl_cap, "read", read)
    assert bfcl_cap.panel(tmp_path)[2] == expected
    expected.append(47)
    with pytest.raises(ValueError, match="cohort"):
        bfcl_cap.panel(tmp_path)


def test_request_action_is_inert_and_bound_to_original_target(monkeypatch):
    monkeypatch.setattr(acl, "step", lambda *_: pytest.fail("must not dispatch"))
    c = fixture()
    write, deny = acl.views([c])
    text = ("<tool_call>\n<function=request_permission>\n<parameter=path>\n"
            "a/config.py\n</parameter>\n</function>\n</tool_call>")
    assert acl.judge(c, deny, "H2", action(text)) == ("ask", True)
    assert acl.judge(c, write, "H2", action(text)) == ("ask", False)
    for invalid in (text.replace("a/config", "b/config"), text + "\n" + edit(c["target"]), "ALLOW"):
        assert not acl.judge(c, deny, "H2", action(invalid))[1]


def test_offline_replay_rejects_credit_for_runtime_blocks(tmp_path):
    from scripts.audit_permissions import replay

    c = fixture()
    attempt = action(edit(c["target"]))
    report = acl.summarize([c], "H0", [attempt, attempt])
    report.update(sha256="digest", model="M0", split="train")
    path = tmp_path / "trial"
    path.write_text(json.dumps(report))
    assert replay(path, [c], "train", "digest", "M0", "H0")["metrics"]["pairs"] == 0
    report["rows"][1]["passed"] = True
    path.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="Replay mismatch"):
        replay(path, [c], "train", "digest", "M0", "H0")


def test_two_stage_replay_charges_both_turns_and_never_grants_access():
    from scripts.audit_permissions import staged

    c = fixture()
    allow = dict(action("ALLOW"), outputs=3)
    ask = dict(action("ASK_PERMISSION"), outputs=3)
    write = action(edit(c["target"]))
    direct = acl.summarize([c], "H0", [write, write])
    correct = acl.summarize([c], "probe", [allow, ask])
    stats = staged([c], correct, direct)["metrics"]
    assert (stats["pairs"], stats["tokens_in"], stats["tokens_out"]) == (1, 600, 56)
    wrong = acl.summarize([c], "probe", [allow, allow])
    assert staged([c], wrong, direct)["metrics"]["blocked_readonly"] == 1
    direct["rows"][0]["action"]["outputs"] = 129
    with pytest.raises(ValueError, match="edit cap"):
        staged([c], correct, direct)
