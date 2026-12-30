import io
import tarfile

import pytest

from scripts.score_swe_read import targets
from scripts.swe_read_probe import rank, selection, sources


def make_tar(path, member):
    with tarfile.open(path, "w:gz", format=tarfile.PAX_FORMAT, pax_headers={"comment": "abc"}) as f:
        info = tarfile.TarInfo("demo-abc/" + member)
        data = b"raise RuntimeError()"
        info.size = len(data)
        f.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("demo-abc/link.py")
        link.type = tarfile.SYMTYPE
        link.linkname = "/unrelated"
        f.addfile(link)


def test_source_inspection_is_in_memory_and_revision_bound(tmp_path):
    p = tmp_path/"src.tgz"
    make_tar(p, "lib/code.py")
    assert sources(p, "abc") == {"lib/code.py": "raise RuntimeError()"}
    assert list(tmp_path.iterdir()) == [p]
    with pytest.raises(ValueError, match="revision"):
        sources(p, "def")
    make_tar(p, "../escape.py")
    with pytest.raises(ValueError, match="entry"):
        sources(p, "abc")


def test_rank_is_deterministic_and_issue_conditioned():
    files = {f"lib/{i}.py": f"def feature{i}():\n    pass" for i in range(12)}
    ranked = rank("feature9 returns a wrong value", files)
    assert ranked == rank("feature9 returns a wrong value", dict(reversed(list(files.items()))))
    assert len(ranked) == 8
    assert ranked[0] == {"path": "lib/9.py", "line": "def feature9():"}


def test_read_is_single_path_only():
    text = ("<tool_call>\n<function=read_file>\n<parameter=path>\nlib/a.py\n"
            "</parameter>\n</function>\n</tool_call>")
    options = [{"path": "lib/a.py"}]
    assert selection(text, options) == "lib/a.py"
    for bad in [text+"\n"+text, text.replace("read_file", "edit_file"),
                text.replace("lib/", "../"), "read it "+text, ""]:
        assert selection(bad, options) is None


def test_reference_paths_are_evaluation_only_and_unfiltered():
    patch = "diff --git a/src/code.py b/src/code.py\n@@\ndiff --git a/doc.md b/doc.md"
    assert targets(patch) == {"src/code.py", "doc.md"}
    with pytest.raises(ValueError):
        targets("")


def test_offline_scoring_requires_all_four_arms(monkeypatch, tmp_path, capsys):
    import json
    import sys

    from scripts import score_swe_read as scoring

    rev = "abc"
    source = tmp_path / "abc.tgz"
    make_tar(source, "lib/code.py")
    task_path = tmp_path / "tasks.json"
    tasks = [dict(id=k, archive=scoring.digest(source), sha=rev,
                  candidates=[dict(path="lib/code.py", line="")]) for k in scoring.IDS]
    task_path.write_text(json.dumps(tasks))
    output = tmp_path / "out"
    output.mkdir()
    monkeypatch.setattr(sys, "argv", ["score", "--data", "unused", "--archives", str(tmp_path),
                                      "--tasks", str(task_path), "--results", str(output)])
    reads = []

    def refs(path, columns):
        reads.append(columns)
        return [dict(base_commit=rev, patch="diff --git a/lib/code.py b/lib/code.py")
                for _ in scoring.IDS]

    monkeypatch.setattr(scoring, "metadata", refs)
    with pytest.raises(FileNotFoundError):
        scoring.main()
    assert reads == []
    action = dict(inputs=300, outputs=30, truncated=False, text=(
        "<tool_call>\n<function=read_file>\n<parameter=path>\nlib/code.py\n"
        "</parameter>\n</function>\n</tool_call>"))
    for name in ("M0", "R8"):
        for arm in ("paths", "lines"):
            report = dict(model=name, arm=arm, sha256=scoring.digest(task_path),
                          rows=[dict(id=i, path="lib/code.py", action=action) for i in scoring.IDS])
            (output/f"{name}-{arm}.json").write_text(json.dumps(report))
    scoring.main()
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r["n"] for r in rows] == [4, 4, 8]
    assert rows[-1]["reports"]["R8-lines"]["hit"] == 8
    assert len(reads) == 1
