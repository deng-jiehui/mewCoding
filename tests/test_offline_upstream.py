import json
import zipfile

import pytest

from scripts.own_eval import offline_upstream as screen


def report(outcomes, *, code=0, invalid=()):
    return dict(exit=code, invalid=invalid, outcomes=outcomes)


def pair(monkeypatch, *reports):
    stream = iter(reports)
    calls = []

    def run(files, libs, target):
        calls.append(target)
        value = next(stream)
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(screen, "run", run)
    result = screen.pair({}, {})
    assert calls == [".", "."]
    return result


def test_order_irrelevant_but_all_raw_ids_required(monkeypatch):
    good = {"a": "passed", "b": "passed"}
    assert pair(monkeypatch, report(good), report(dict(reversed(list(good.items())))))["ok"]
    a, b = [report({f"test_f[<function <lambda> at 0x{x}>]": "passed" for x in ids})
            for ids in (("11", "22"), ("33", "44"))]
    changed = pair(monkeypatch, a, b)
    assert not changed["ok"] and not changed["reproducible"]
    assert changed["left_only"] == changed["right_only"] == 2


@pytest.mark.parametrize("value", [
    report({}), report({"a": "passed"}, code=1), report({"a": "failed"}, code=1),
    report({"a": "passed", "b": "skipped"}), report({"a": "passed"}, invalid=["b"]),
    ValueError("collection error"), TimeoutError("deadline"),
])
def test_repeated_bad_controls_cannot_pass(monkeypatch, value):
    assert not pair(monkeypatch, value, value)["ok"]


def test_worker_boundary_failure_aborts(monkeypatch):
    def fail(*args):
        raise RuntimeError("Unexpected write")

    monkeypatch.setattr(screen, "run", fail)
    with pytest.raises(RuntimeError, match="Unexpected write"):
        screen.pair({}, {})


def test_dependency_filter_and_integrity(tmp_path):
    wheel = tmp_path / "demo.whl"
    with zipfile.ZipFile(wheel, "w") as z:
        z.writestr("example.py", b"x = 1")
        z.writestr("native.so", b"blocked")
        z.writestr("startup.pth", b"blocked")
    additions = {wheel.name: screen.digest(wheel)}
    assert screen.dependencies(tmp_path, {}, additions) == {"example.py": b"x = 1"}
    with pytest.raises(ValueError, match="collision"):
        screen.dependencies(tmp_path, {"example.py": b""}, additions)
    wheel.write_bytes(b"changed")
    with pytest.raises(ValueError):
        screen.dependencies(tmp_path, {}, additions)


def test_frozen_upstream_versions():
    path = screen.checked(screen.HERE / "offline_sources.json", screen.SOURCES)
    pins = json.loads(path.read_bytes())["sources"]
    assert len(pins) == len(screen.panel.REPOS) == 6
    for pin, repo in zip(pins, screen.panel.REPOS, strict=True):
        assert pin["rev"].startswith(repo.rsplit(".", 1)[1])
        assert len(pin["rev"]) == 40 and len(pin["sha"]) == 64
