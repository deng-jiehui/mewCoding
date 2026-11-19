"""T3 证据分段读取。"""

import subprocess

import pytest

from mewcode import context as api
from mewcode.providers.base import ToolCallDone
from mewcode.tools.base import ToolResult


def _store(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    path = tmp_path / "a.txt"
    path.write_text("before", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "a.txt"], check=True)
    snap = api.capture_repository(tmp_path)
    store = api.EvidenceStore(tmp_path, "task", "main")
    ref = store.record_tool_result(
        ToolCallDone("call", "run_command", {"command": "echo"}),
        ToolResult("0123456789", exit_code=0),
        before=snap, after=snap,
    )
    return store, ref, tmp_path


def test_read_slice_returns_bounded_content_and_cursor(tmp_path):
    store, ref, cwd = _store(tmp_path)

    first = store.read_slice(ref.id, offset=2, limit=3, cwd=cwd)

    assert first.content == "234"
    assert first.offset == 2
    assert first.next_offset == 5
    assert first.total_chars == 10
    assert first.validity == "valid"


def test_read_slice_marks_changed_repository_stale(tmp_path):
    store, ref, cwd = _store(tmp_path)
    (cwd / "a.txt").write_text("changed", encoding="utf-8")

    result = store.read_slice(ref.id, cwd=cwd)

    assert result.validity == "stale"
    assert result.content == "0123456789"


def test_read_slice_rejects_invalid_window_and_foreign_id(tmp_path):
    store, ref, cwd = _store(tmp_path)

    with pytest.raises(ValueError):
        store.read_slice(ref.id, offset=-1, cwd=cwd)
    with pytest.raises(ValueError):
        store.read_slice(ref.id, limit=0, cwd=cwd)
    with pytest.raises(ValueError):
        store.read_slice("ev-" + "f" * 32, cwd=cwd)
