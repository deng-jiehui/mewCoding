import pytest

from scripts.own_eval import paired_panel as panel, repo_audit


def test_source_docs_do_not_inflate_unit_recovery():
    units = [f"test_inflection.py::{i}" for i in range(455)]
    docs = [f"inflection/__init__.py::{i}" for i in range(12)]
    inventory = units + docs
    result = repo_audit.split(inventory, units[:2]+docs[:1], units[1:3])
    assert result["suite"] == dict(passed=465, fixed=2, lost=1)
    assert result["unit"] == dict(passed=453, fixed=1, lost=1)
    assert result["doc"] == dict(passed=12, fixed=1, lost=0)
    with pytest.raises(ValueError, match="Unknown"):
        repo_audit.split(inventory, [], ["other"])
    with pytest.raises(ValueError, match="inventory"):
        repo_audit.split(inventory[:-1]+[units[0]], [], [])


def test_probes_ignore_repeated_inputs_skips_and_non_literals():
    doc = """>>> f(9)  # doctest: +SKIP
1
>>> f(g())
2
>>> f([1])
3
>>> list(f([1]))
[3]
>>> f([2])
4
>>> f([3])
5
"""
    assert list(panel.probes(doc, "f")) == ["assert f([1]) == 3", "assert f([2]) == 4"]


def test_nested_test_overlap_on_second_probe_and_no_implementation_in_task():
    pin = dict(repo="org/lib", prefix="lib/")
    files = {"lib/foo.py": b'''def f(x):
    """Convert inputs.

    >>> f(20)
    4
    >>> f(30)
    6
    """
    return x // 5
'''}
    item, = panel.select(0, pin, files)
    assert "return" not in str(item)
    assert panel.disjoint(files, item)
    assert not panel.disjoint({**files, "lib/tests/test_module.py": b"cases = [30]"}, item)
    assert not panel.disjoint({**files, "lib/abc_test.py": b"arg = 20"}, item)
    assert not panel.disjoint(files, dict(item, description="6"))
    assert not panel.select(0, pin, {"lib/tests/test_foo.py": files["lib/foo.py"]})


def test_single_repository_cannot_advance_or_refill(monkeypatch, tmp_path):
    monkeypatch.setattr(panel, "pins_for", lambda _: [dict(sha="a", rev="b")]*2)
    monkeypatch.setattr(panel, "source", lambda *_: {"LICENSE": b"ok"})
    monkeypatch.setattr(panel, "select", lambda i, *_: [dict(repo=i, rank=r) for r in range(5)])
    monkeypatch.setattr(panel, "disjoint", lambda files, t: t["repo"] == 0 or t["rank"] == 4)
    panel.screen(tmp_path)
    frozen = repo_audit.read(tmp_path / "tasks.json")
    assert len(frozen["tasks"]) == 8
    result = repo_audit.read(tmp_path / "screen.json")
    assert result["stop"] and result["libraries"] == [0] and result["disjoint"] == list(range(4))
