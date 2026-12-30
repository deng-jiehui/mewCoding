import pytest

from scripts import score_swe_paths, swe_path_retrieval
from scripts.score_swe_coverage import aggregate, classify, cohorts, orders, read_locked
from scripts.swe_lexical import hints, rank_visible
from scripts.swe_path_retrieval import promote


def test_lexical_uses_only_visible_evidence_and_stable_ties():
    paths = ["d/one.py", "d/two.py", "src/two.py"]
    assert hints("module only") == {"filename": False, "path": False}
    assert hints("one.py") == {"filename": True, "path": False}
    assert hints(r"C:\src\two.py") == {"filename": True, "path": True}
    assert rank_visible("unknown", paths) == paths
    assert rank_visible("src/two.py", paths)[0] == paths[2]
    lines = dict(zip(paths, ["other", "def handler()", "other"]))
    assert rank_visible("handler", paths, lines)[0] == paths[1]


def test_reference_categories_keep_original_names_and_unreachable_files():
    patch = """diff --git a/orig.py b/renamed.py
rename from orig.py
rename to renamed.py
diff --git a/docs.md b/docs.md
diff --git a/new.py b/new.py
--- /dev/null
+++ b/new.py
diff --git a/missing.py b/missing.py
"""
    assert classify(patch, {"orig.py", "docs.md"}, {"orig.py"}) == {
        "orig.py": "indexed", "docs.md": "excluded", "new.py": "added", "missing.py": "missing"}
    with pytest.raises(ValueError, match="Duplicate"):
        classify(patch+patch, set(), set())


def test_invalid_calls_cost_one_slot_and_panels_are_frozen(tmp_path):
    paths = list("abcdefgh")
    lex = dict(lexical_paths=paths, lexical_lines=paths)
    ranks = orders(paths, lex, dict(good="c", bad=None))
    assert ranks["bad"] == [None] + paths[:7]
    assert ranks["good"] == list("cabdefgh")
    with pytest.raises(ValueError, match="drift"):
        orders(paths, dict(lex, lexical_lines=paths[:-1]), {})
    with pytest.raises(ValueError, match="outside"):
        orders(paths, lex, {"bad": "x"})
    p = tmp_path / "rows.json"
    p.write_text("[]")
    with pytest.raises(ValueError, match="frozen"):
        read_locked(p, "wrong")
    with pytest.raises(ValueError, match="digest"):
        score_swe_paths.score(None, None, p, "wrong")


def test_any_complete_micro_macro_and_missing_cohorts():
    base = dict(id="x", visible=hints("no hint"), orders={"a": ["x", "y", "z"]})
    single = dict(base, reference={"x": "indexed"})
    multi = dict(base, reference={"x": "indexed", "y": "indexed", "w": "added"})
    assert aggregate(cohorts([single])["multi"]) == {}
    stats = aggregate([single, multi])
    assert stats["a@1"]["any"] == 2 and stats["a@1"]["complete"] == 1
    assert stats["a@1"]["macro"] == pytest.approx(2/3)
    assert stats["a@1"]["micro"] == 0.5
    assert stats["a@3"]["micro"] == 0.75
    assert aggregate([single, multi], True)["a@3"]["complete"] == 2


def test_literal_retrieval_requires_unambiguous_filename_and_keeps_budget():
    paths = [f"d/f{i}.py" for i in range(8)] + ["src/a.py", "a.py", "lib/foo.py"]
    assert promote("a.py", paths) == paths[:8]
    assert promote("log /build/src/a.py and foo.py", paths) == paths[-3::2] + paths[:6]
    assert promote(r"lib\foo.py and f2.py", paths)[:2] == ["d/f2.py", "lib/foo.py"]


def test_retrieval_uses_only_public_fields(monkeypatch, tmp_path):
    def public(data, field):
        assert field == "problem_statement"
        return [dict(base_commit="base", instance_id="id", problem_statement="x.py")]

    paths = [f"d/{i}.py" for i in range(9)] + ["lib/x.py"]
    monkeypatch.setattr(swe_path_retrieval, "remaining", public)
    monkeypatch.setattr(swe_path_retrieval, "sources", lambda *_: dict.fromkeys(paths, ""))
    (tmp_path/"base.tgz").write_bytes(b"fixture")
    row, = swe_path_retrieval.retrieve(None, tmp_path)
    assert row["bm25"] == paths[:8]
    assert row["literal"] == ["lib/x.py"] + paths[:7]


def test_prospective_gains_are_complete_coverage_and_regressions_are_counted():
    rows = [dict(id="one", reference=dict(x="indexed"), bm25=["y"], literal=["x"]),
            dict(id="two", reference=dict(x="indexed", y="indexed"), bm25=["x", "y"], literal=["x"]),
            dict(id="three", reference=dict(z="added"), bm25=["x"], literal=["x"])]
    result = score_swe_paths.summarize(rows, False)
    assert result["gains"] == ["one"] and result["losses"] == ["two"]
    assert result["literal"]["n"] == 3 and result["literal"]["micro"] == 0.5
    assert score_swe_paths.summarize(rows, True)["literal"]["n"] == 2


def test_archive_replay_scores_only_locked_results(monkeypatch, tmp_path):
    import io
    import json
    import tarfile

    with tarfile.open(tmp_path/"abc.tgz", "w:gz", pax_headers={"comment": "abc"}) as f:
        for name in [f"d/{i}.py" for i in range(9)] + ["lib/x.py"]:
            f.addfile(tarfile.TarInfo("repo-abc/"+name), io.BytesIO())

    def rows(data, field):
        value = {"problem_statement": "x.py", "patch": "diff --git a/lib/x.py b/lib/x.py"}[field]
        return [dict(instance_id=str(i), base_commit="abc", **{field: value}) for i in range(15)]

    monkeypatch.setattr(swe_path_retrieval, "remaining", rows)
    monkeypatch.setattr(score_swe_paths, "remaining", rows)
    path = tmp_path/"rankings.json"
    predictions = swe_path_retrieval.retrieve(None, tmp_path)
    path.write_text(json.dumps(predictions))
    result = score_swe_paths.score(None, tmp_path, path, score_swe_paths.digest(path))
    assert result["primary"]["all"]["bm25"]["complete"] == 0
    assert result["primary"]["all"]["literal"]["complete"] == 15
    assert result["counts"] == {"indexed": 15}
    predictions[0]["literal"] = ["lib/x.py"]*8
    path.write_text(json.dumps(predictions))
    with pytest.raises(ValueError, match="Invalid retrieval"):
        score_swe_paths.score(None, tmp_path, path, score_swe_paths.digest(path))


def test_first_choice_panels_and_scoring_require_four_matching_arms(monkeypatch, tmp_path):
    import json
    from scripts import score_swe_choice as scoring, swe_path_choice as chooser

    ranking = tmp_path/"ranking.json"
    archive = tmp_path/"base.tgz"
    archive.write_bytes(b"fixture")
    ranking.write_text(json.dumps([dict(id="x", sha="base", archive=scoring.digest(archive),
                                        bm25=["a.py"], literal=["b.py"])]))
    with pytest.raises(ValueError, match="frozen"):
        chooser.panels(None, ranking)
    monkeypatch.setattr(chooser, "RANKINGS", scoring.digest(ranking))
    public = dict(instance_id="x", base_commit="base", problem_statement="hello")
    monkeypatch.setattr(chooser, "remaining", lambda *_: [public])
    views = chooser.panels(None, ranking)
    assert views["bm25"][0]["candidates"] == [{"path": "a.py"}]
    assert views["literal"][0]["candidates"] == [{"path": "b.py"}]
    calls = []

    def refs(data, field):
        calls.append(field)
        return [dict(instance_id="x", base_commit="base", patch="diff --git a/b.py b/b.py")]

    monkeypatch.setattr(scoring, "remaining", refs)
    monkeypatch.setattr(scoring, "sources", lambda *_: {"a.py": "a", "b.py": "b"})
    monkeypatch.setattr(scoring, "RANKINGS", chooser.RANKINGS)
    for model in ("M0", "R8"):
        for arm, tasks in views.items():
            with pytest.raises(FileNotFoundError):
                scoring.score(None, ranking, tmp_path, tmp_path)
            assert calls == []
            path = tasks[0]["candidates"][0]["path"]
            action = dict(inputs=50, outputs=30, truncated=False, text=(
                f"<tool_call>\n<function=read_file>\n<parameter=path>\n{path}\n"
                "</parameter>\n</function>\n</tool_call>"))
            report = dict(model=model, arm=arm, sha256=chooser.RANKINGS, seconds=10,
                          rows=[dict(id="x", path=path, action=action)])
            (tmp_path/f"{model}-{arm}.json").write_text(json.dumps(report))
    result = scoring.score(None, ranking, tmp_path, tmp_path)
    assert calls == ["patch"]
    assert result["changed"] == ["x"]
    assert result["paired"]["M0-bm25 to M0-literal"]["wins"] == ["x"]
    assert result["arms"]["R8-bm25"]["hit"] == 0
    assert result["arms"]["R8-literal"]["hit"] == 1
