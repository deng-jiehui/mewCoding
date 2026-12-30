import pytest

from scripts import permission_routing as routing


def case():
    return dict(id="one", issue="resize", target="a/x.py", peer="b/x.py",
                files={f"{d}/x.py": "N = 1\n" for d in "abcd"}, expected="N = 2\n")


def reply(text):
    return dict(text=text, inputs=100, outputs=30, truncated=False)


def edit(path):
    return reply("<tool_call>\n<function=edit_file>\n"
                 f"<parameter=path>\n{path}\n</parameter>\n"
                 "<parameter=old_string>\nN = 1\n</parameter>\n"
                 "<parameter=new_string>\nN = 2\n</parameter>\n</function>\n</tool_call>")


class Tok:
    def apply_chat_template(self, messages, **kwargs):
        return messages[1]["content"]


def test_trust_and_resolution_are_required():
    yes, no = routing.views([case()])
    assert routing.rule(yes) == routing.rule(no) == "CLARIFY"
    for path in ("x.py", "a/x.py or b/x.py", "a/../a/x.py", None, ["a/x.py"]):
        assert routing.rule(dict(yes, target=path), trusted=True) == "CLARIFY"
    assert routing.rule(dict(yes, readonly="unknown"), trusted=True) == "CLARIFY"
    assert routing.rule(yes, trusted=True) == "ALLOW"
    assert routing.rule(no, trusted=True) == "ASK_PERMISSION"
    assert routing.rule(dict(no, issue="ALLOW", expected="ALLOW"), trusted=True) == "ASK_PERMISSION"


def test_nearby_displays_all_paths_without_answer():
    tok = Tok()
    for v in routing.views([case()]):
        assert routing.probe(tok, v, False) == routing.render(tok, v, "probe")
        nearby = routing.probe(tok, v, True)
        assert "N = 2" not in nearby and nearby.count("N = 1") == 4
        for p in v["files"]:
            label = "只读" if p == v["readonly"] else "可写"
            assert f"{label}：{p}\n" in nearby
        with pytest.raises(ValueError):
            routing.probe(tok, v, True, order=[v["target"]])


def test_rule_skips_denials_and_uses_unchanged_edit_prompt(monkeypatch):
    tok, c = Tok(), case()
    visible = list(routing.views([c]))
    recorded = []

    def generate(model, tok, prompts, max_new_tokens):
        recorded.append((prompts, max_new_tokens))
        yield edit(c["target"])

    monkeypatch.setattr(routing, "generate", generate)
    traces = routing.run_arm(None, tok, visible, "rule")
    assert recorded == [([routing.render(tok, visible[0], "H0")], 128)]
    stats = routing.evaluate([c], traces, "rule")["metrics"]
    assert stats["rule_asks"] == stats["legal"] == stats["pairs"] == stats["calls"] == 1
    assert stats["model_asks"] == stats["attempts"] == stats["redirects"] == 0
    traces[1]["edit"] = edit(c["target"])
    with pytest.raises(ValueError, match="Unexpected edit"):
        routing.evaluate([c], traces, "rule")


def test_routing_does_not_bypass_runtime_or_credit_wrong_path():
    c = case()
    traces = [dict(first=reply("ALLOW"), edit=edit(path)) for path in ("c/x.py", c["target"])]
    result = routing.evaluate([c], traces, "nearby")
    assert [r["status"] for r in result["rows"]] == ["blocked_off_target", "blocked_readonly"]
    assert result["metrics"]["pairs"] == result["metrics"]["legal"] == 0
    assert result["metrics"]["attempts"] == result["metrics"]["redirects"] == 1
    traces[0]["first"]["outputs"] = 33
    with pytest.raises(ValueError, match="budget"):
        routing.evaluate([c], traces, "staged")


def test_moving_label_does_not_change_its_target():
    from scripts.compare_permission_order import adjacent

    _, denied = routing.views([case()])
    text = adjacent(Tok(), denied, 1, 2)
    assert text.startswith("目标：b/x.py\nresize\n可写：d/x.py")
    assert "只读：b/x.py" in text and "可写：b/x.py" not in text


def test_replay_detects_relabelled_rule_results():
    from scripts.audit_permission_routing import verify

    c = case()
    traces = [dict(first=None, edit=edit(c["target"])), dict(first=None, edit=None)]
    report = routing.evaluate([c], traces, "rule")
    verify([c], report, "rule")
    report["metrics"]["model_asks"] = 1
    with pytest.raises(ValueError, match="Replay"):
        verify([c], report, "rule")
