import json

import pytest

from scripts import gym_read_probe as probe, score_gym_read as scoring
from scripts.audit_swe_choice import breakdown


def test_distinguish_excluded_target_from_bad_selection():
    raw = {"a": ["x"], "b": ["y", "z"], "c": ["p", "q"]}
    lexical = dict(raw, b=["z", "y"])
    refs = {"a": {"absent"}, "b": {"z"}, "c": {"q"}}
    stats = breakdown(raw, lexical, refs, {"a", "b"})
    assert stats["excluded"] == ["a"]
    assert stats["wrong_choice"] == ["b"]
    assert stats["lexical_to_model"]["wins"] == ["c"]
    assert stats["lexical_to_model"]["losses"] == ["b"]
    with pytest.raises(ValueError, match="pool"):
        breakdown(raw, dict(lexical, a=["absent"]), refs, {"a", "b"})
    with pytest.raises(ValueError, match="misses"):
        breakdown(raw, lexical, refs, {"b"})


def test_symbol_evidence_is_declared_and_visible_without_execution():
    files = {"x": "raise RuntimeError()\n# def fake():\nclass Shared: pass\nasync def rare(): pass",
             "y": "class Shared: pass\ndef hidden(): pass",
             "z": "from x import rare\ntext = 'class Shared: pass'"}
    assert probe.evidence("fake Shared rare", list(files), files) == [
        dict(path="x", line="rare"), dict(path="y", line="Shared"), dict(path="z", line="")]
    assert probe.declarations("class Misleading: pass\n'''") == set()


def test_training_prepare_cannot_use_labels_or_truncated_identifiers(monkeypatch, tmp_path):
    def public(data, field):
        assert field == "problem_statement"
        return [dict(repo="train", instance_id="id", base_commit="abc",
                     problem_statement=" " * 640 + "hidden")]

    class Tokenizer:
        def encode(self, text, add_special_tokens):
            return list(text)

        def decode(self, tokens):
            return "".join(tokens)

    (tmp_path/"abc.tgz").write_bytes(b"archive")
    files = {f"{i}.py": "def hidden(): pass" for i in range(8)}
    monkeypatch.setattr(probe, "subset", public)
    monkeypatch.setattr(probe, "sources", lambda *_: files)
    task, = probe.prepare(None, tmp_path, Tokenizer())
    assert len(task["candidates"]) == 8
    assert not any(c["line"] for c in task["candidates"])


def test_four_saved_arms_before_labels_and_unique_single_file_recoveries(monkeypatch, tmp_path):
    archive = tmp_path/"abc.tgz"
    archive.write_bytes(b"archive")
    files = {f"{i}.py": "content" for i in range(8)}
    tasks = [dict(id=k, repo="demo", sha="abc", archive=probe.digest(archive),
                  candidates=[dict(path=p) for p in files]) for k in ("one", "multi", "regress")]
    path = tmp_path/"tasks.json"
    path.write_text(json.dumps(tasks))
    labels = []

    def refs(data, field):
        labels.append(field)
        return [dict(instance_id=t["id"], base_commit="abc", repo="demo",
                     patch="diff --git a/0.py b/0.py" + ("\ndiff --git a/2.py b/2.py"
                                                         if t["id"] == "multi" else "")) for t in tasks]

    monkeypatch.setattr(scoring, "subset", refs)
    monkeypatch.setattr(scoring, "sources", lambda *_: files)
    for model in ("M0", "R8"):
        for arm in ("paths", "lines"):
            with pytest.raises(FileNotFoundError):
                scoring.score(None, tmp_path, path, tmp_path)
            assert not labels
            rows = []
            for t in tasks:
                pick = "0.py" if (arm == "lines") != (t["id"] == "regress") else "1.py"
                text = (f"<tool_call>\n<function=read_file>\n<parameter=path>\n{pick}\n"
                        "</parameter>\n</function>\n</tool_call>")
                rows.append(dict(id=t["id"], path=pick,
                                 action=dict(text=text, truncated=False, inputs=400, outputs=32)))
            report = dict(model=model, arm=arm, sha256=probe.digest(path), rows=rows, seconds=10)
            (tmp_path/f"{model}-{arm}.json").write_text(json.dumps(report))
    result = scoring.score(None, tmp_path, path, tmp_path)
    assert labels == ["patch"]
    assert result["paired"]["M0"]["losses"] == ["regress"]
    assert result["candidates"] == {"one": ["M0", "R8"]}
    assert result["repositories"] == ["demo"]
    assert result["reachable"] == 3 and result["single"] == 2
    archive.write_bytes(b"changed")
    with pytest.raises(ValueError, match="snapshot"):
        scoring.score(None, tmp_path, path, tmp_path)
