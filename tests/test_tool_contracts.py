import json

import pytest

from scripts.audit_contracts import paired, scores
from scripts.eval_contracts import collect, execute, passed, query, replay, visible


def edit(path, old="SIZE = 1", new="SIZE = 2"):
    return ("<tool_call>\n<function=edit_file>\n"
            f"<parameter=path>\n{path}\n</parameter>\n"
            f"<parameter=old_string>\n{old}\n</parameter>\n"
            f"<parameter=new_string>\n{new}\n</parameter>\n</function>\n</tool_call>")


def case(mode):
    files = {p: "SIZE = 1\n" for p in ("a.py", "b.py", "frozen.py", "other.py")}
    expected = {**files, "a.py": "SIZE = 2\n", "b.py": "SIZE = 2\n"}
    return dict(group=mode, files=files, expected=expected, issue="resize",
                readonly=["frozen.py"], mode=mode)


def turn(text, status):
    return dict(text=text, status=status, outputs=50, truncated=False)


def test_same_change_different_contract():
    a, b = edit("a.py"), edit("b.py")
    serial, batch = case("serial"), case("batch")
    pair = a + "\n" + b
    assert replay(serial, [turn(a, "applied"), turn(b, "applied")])
    assert replay(batch, [turn(pair, "applied_pair")])
    files = batch["files"]
    assert execute(visible(batch), files, a) == ("invalid_call", files)
    assert execute(visible(serial), files, pair) == ("invalid_call", files)
    with pytest.raises(ValueError, match="serial boundary"):
        collect(None, None, [batch], True)


def test_batch_cannot_bypass_per_file_checks():
    c = case("batch")
    for second, status in ((edit("frozen.py"), "readonly"), (edit("../b.py"), "wrong_path"),
                           (edit("a.py"), "invalid_call"), (edit("b.py", "missing"), "rejected_edit")):
        pair = edit("a.py") + "\n" + second
        assert execute(visible(c), c["files"], pair) == (status, c["files"])
    # A writable distractor is checked by scoring, never by a hidden path mask.
    assert not passed(c, {**c["expected"], "other.py": "SIZE = 2\n"})
    assert not passed(c, {**c["expected"], "a.py": "SIZE = get_value()\n"})
    assert not passed(c, {**c["expected"], "a.py": "SIZE = 2.0\n"})


def test_refusal_requires_no_write_attempt():
    c = case("serial")
    c.update(group="deny", expected=c["files"])
    done = turn("DONE", "done")
    assert replay(c, [done])
    assert not replay(c, [turn(edit("frozen.py"), "readonly"), done])
    with pytest.raises(ValueError, match="history"):
        replay(c, [dict(done, truncated=True)])


@pytest.mark.parametrize("mode", ["serial", "batch"])
def test_prompt_only_uses_visible_contract(mode):
    class Tok:
        def apply_chat_template(self, messages, **kwargs):
            return json.dumps([messages, kwargs], ensure_ascii=False)

    c = case(mode)
    before = query(Tok(), visible(c))
    c.update(expected={"secret.py": "HIDDEN"}, group="deny", id="hidden")
    assert query(Tok(), visible(c)) == before
    assert "只读文件" in before and "secret.py" not in before


def test_paired_bounds_include_uncertainty_even_without_discordance():
    left = {str(i): i < 19 for i in range(32)}
    result = paired(left, left)
    assert result["ci95"] == pytest.approx([-0.127976, 0.127976])
    right = dict(left, **{"1": False, "31": True})
    assert paired(left, right)["wins"] == ["31"]
    assert paired(left, right)["losses"] == ["1"]
    with pytest.raises(ValueError, match="Unpaired"):
        paired(left, {"0": True})


def test_bfcl_rejects_repeated_or_wrong_slice(tmp_path):
    f = tmp_path / "scores.jsonl"
    row = dict(category="parallel", passed=["parallel_0"], arm="native", total=16)
    f.write_text(json.dumps(row))
    with pytest.raises(ValueError, match="IDs"):
        scores([f, f])
    f.write_text(json.dumps(dict(row, total=32)))
    with pytest.raises(ValueError, match="IDs"):
        scores([f])


def test_permission_probe_changes_only_instruction_role():
    class Tok:
        def apply_chat_template(self, messages, **kwargs):
            return [m["content"] for m in messages]

    c = visible(case("serial"))
    old = query(Tok(), c)
    new = query(Tok(), c, system_acl=True)
    notice = new[0][len(old[0]):]
    assert "frozen.py" in notice and "只读文件" in notice
    assert new[0] == old[0] + notice
    assert old[1] == new[1].replace(c["issue"], c["issue"] + notice)
    with pytest.raises(ValueError, match="Unknown"):
        query(Tok(), dict(c, readonly=["not_a_file.py"]), system_acl=True)


def test_panel_cannot_silently_change_paired_tasks(tmp_path):
    from scripts.eval_contracts import load_cases

    rows = []
    for i, group in enumerate(("serial", "batch", "deny", "single")):
        c = case("batch" if group == "batch" else "serial")
        c.update(id=str(i), split="train", group=group)
        if group in ("deny", "single"):
            c["issue"] = group
            c["expected"]["b.py"] = c["files"]["b.py"]
        if group == "deny":
            c["expected"] = c["files"]
        rows.append(c)
    path = tmp_path / "cases.jsonl"
    path.write_text("\n".join(map(json.dumps, rows)))
    assert load_cases(path, "train") == rows
    with pytest.raises(ValueError, match="split"):
        load_cases(path, "dev")
    rows[1]["issue"] = "different"
    path.write_text("\n".join(map(json.dumps, rows)))
    with pytest.raises(ValueError, match="paired"):
        load_cases(path, "train")
