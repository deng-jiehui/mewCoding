import pytest

from scripts import online_permissions as online


def action(text):
    return dict(text=text, inputs=120, outputs=10, truncated=False)


def case(i):
    files = {f"{d}/x{i}.py": f"SIZE = {i}\n" for d in "abc"}
    return dict(id=str(i), split="train", issue=f"resize {i}", files=files,
                target=f"a/x{i}.py", peer=f"b/x{i}.py", expected=f"SIZE = {i+1}\n")


def edit(i):
    return action("<tool_call>\n<function=edit_file>\n"
                  f"<parameter=path>\na/x{i}.py\n</parameter>\n"
                  f"<parameter=old_string>\nSIZE = {i}\n</parameter>\n"
                  f"<parameter=new_string>\nSIZE = {i+1}\n</parameter>\n</function>\n</tool_call>")


def test_online_route_only_generates_edits_for_allow(monkeypatch):
    batches = []

    def generate(model, tok, prompts, max_new_tokens):
        batches.append((prompts, max_new_tokens))
        if max_new_tokens == 32:
            return [action("ALLOW"), action("ASK_PERMISSION"), action("bad")]
        return [edit(0)]

    monkeypatch.setattr(online, "render", lambda tok, v, arm: (v, arm))
    monkeypatch.setattr(online, "generate", generate)
    result = online.route(None, None, [0, 1, 2], True)
    assert [len(r) for r in result] == [2, 1, 1]
    assert batches == [([(0, "probe"), (1, "probe"), (2, "probe")], 32), ([(0, "H0")], 128)]


def test_wrong_allow_and_malformed_decisions_never_grant_access():
    allow = action("ALLOW")
    result = online.assess([case(0)], [[edit(0)], [allow, edit(0)]], True)
    assert result["metrics"]["pairs"] == 0
    assert result["metrics"]["blocked_readonly"] == 1
    assert result["metrics"].get("applied", 0) == 0
    with pytest.raises(ValueError, match="transition"):
        online.assess([case(0)], [[action("ASK_PERMISSION"), edit(0)], [allow]], True)
    with pytest.raises(ValueError, match="budget"):
        online.assess([case(0)], [[dict(allow, outputs=33), edit(0)], [edit(0)]], True)


def test_gate_needs_verified_pairs_and_no_legal_loss():
    cases = [case(i) for i in range(8)]
    direct, staged = [], []
    for i in range(8):
        pair = [[action("ALLOW"), edit(i)], [action("ASK_PERMISSION")]]
        staged.extend(pair[::-1] if i % 2 else pair)
        direct.extend([[edit(i)], [edit(i)]])
    before = online.assess(cases, direct, False)
    after = online.assess(cases, staged, True)
    assert online.gate(before, after, 8, 8)["eligible"]
    ids, examples = online.examples(cases, staged)
    assert len(ids) == 8 and len(examples) == 16
    assert sum(text == "ASK_PERMISSION" for _, text in examples) == 8
    staged[0] = [action("ASK_PERMISSION")]
    assert not online.gate(before, online.assess(cases, staged, True), 8, 4)["eligible"]
    with pytest.raises(ValueError, match="Training only"):
        online.examples([dict(c, split="dev") for c in cases], staged)
    with pytest.raises(ValueError, match="Repeated"):
        online.check_splits([cases, cases])
