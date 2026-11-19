"""目录搜索的证据快照不能把目录当作文件打开。"""

import hashlib
from pathlib import Path
import subprocess

import pytest

from mewcode import context as api
from mewcode.agent.events import AgentDone, StateWarning
from mewcode.providers.base import Done, ToolCallDone
from mewcode.tools.base import ToolResult
from mewcode.tools.search import FindFilesTool, SearchCodeTool
from test_context_runtime import drive


def initialize(directory, git_repo):
    source = directory / "src"
    source.mkdir()
    (source / "sample.py").write_text("VALUE = 7\n", encoding="utf-8")
    if git_repo:
        subprocess.run(["git", "init", "-q", str(directory)],
                       check=True, capture_output=True)
        subprocess.run(["git", "-C", str(directory), "add", "src"],
                       check=True, capture_output=True)
    return source


@pytest.mark.parametrize("git_repo", [False, True])
def test_snapshot_omits_directories_but_keeps_file_and_missing_versions(
    tmp_path, git_repo,
):
    source = initialize(tmp_path, git_repo)
    baseline = api.capture_repository(tmp_path)
    snapshot = api.capture_repository(
        tmp_path, paths=[".", source, "src/sample.py", "missing.py"],
    )
    files = {version.path: version.sha256 for version in snapshot.files}
    assert files == {
        str((tmp_path / "missing.py").resolve()): None,
        str((source / "sample.py").resolve()): hashlib.sha256(
            (source / "sample.py").read_bytes(),
        ).hexdigest(),
    }
    assert snapshot.worktree_hash == baseline.worktree_hash


@pytest.mark.parametrize("git_repo", [False, True])
@pytest.mark.parametrize("directory", [".", "src"])
async def test_directory_searches_preserve_evidence_without_state_warning(
    tmp_path, git_repo, directory,
):
    initialize(tmp_path, git_repo)
    tracker, events, conv = await drive(tmp_path, [
        [ToolCallDone("find", "find_files", {
            "path": directory, "pattern": "**/*.py",
        }), ToolCallDone("search", "search_code", {
            "path": directory, "pattern": "VALUE", "include": "*.py",
        }), Done("tool_use", None)],
        [Done("end_turn", None)],
    ], tools=[FindFilesTool(), SearchCodeTool()])
    assert events[-1] == AgentDone("completed")
    assert not any(isinstance(event, StateWarning) for event in events)
    state = tracker.store.load_state()
    assert not state.active_calls
    assert len(state.evidence) == 2
    assert {ref.call_id for ref in state.evidence} == {"find", "search"}
    for ref in state.evidence:
        record = tracker.evidence_store.read_evidence(ref.id)
        assert "sample.py" in record.content and not record.is_error
        assert ref.before.files == ref.after.files == ()
        expected = "valid" if git_repo else "unknown"
        assert tracker.evidence_store.check_evidence(ref, tmp_path) == expected
    blocks = conv.messages[2].content
    assert {block.evidence_id for block in blocks} == {
        ref.id for ref in state.evidence
    }


def test_file_replaced_by_directory_invalidates_old_evidence(tmp_path):
    source = tmp_path / "sample.py"
    source.write_text("value = 1", encoding="utf-8")
    store = api.EvidenceStore(tmp_path, "task", "main")
    snapshot = api.capture_repository(tmp_path, paths=[source])
    ref = store.record_tool_result(
        ToolCallDone("read", "read_file", {"path": "sample.py"}),
        ToolResult("value = 1"), before=snapshot, after=snapshot,
    )
    source.unlink()
    source.mkdir()
    assert store.check_evidence(ref, tmp_path) == "stale"


def test_real_file_permission_error_is_not_silenced(tmp_path, monkeypatch):
    source = tmp_path / "sample.py"
    source.write_text("value = 1", encoding="utf-8")
    original = Path.open

    def deny(path, *args, **kwargs):
        if path == source:
            raise PermissionError("真实文件不可读")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", deny)
    with pytest.raises(PermissionError, match="真实文件不可读"):
        api.capture_repository(tmp_path, paths=[source])
