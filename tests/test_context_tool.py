"""T3 read_evidence 模型工具。"""

import json
import subprocess

import pytest

from mewcode.context import EvidenceStore, capture_repository
from mewcode.providers.base import ToolCallDone
from mewcode.tools.base import ToolContext, ToolResult
from mewcode.tools.context import ReadEvidenceTool
from mewcode.tools.registry import ToolRegistry


@pytest.mark.asyncio
async def test_read_evidence_returns_bounded_slice_and_validity(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    path = tmp_path / "a.txt"
    path.write_text("before", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "a.txt"], check=True)
    snap = capture_repository(tmp_path)
    store = EvidenceStore(tmp_path, "task", "main")
    ref = store.record_tool_result(
        ToolCallDone("c", "run_command", {"command": "echo"}),
        ToolResult("0123456789", exit_code=0), before=snap, after=snap,
    )
    tool = ReadEvidenceTool(store)

    result = await tool.run(
        ToolContext(cwd=tmp_path), evidence_id=ref.id, offset=2, limit=3,
    )
    payload = json.loads(result.content)

    assert payload["content"] == "234"
    assert payload["next_offset"] == 5
    assert payload["validity"] == "valid"


@pytest.mark.asyncio
async def test_read_evidence_rejects_invalid_id(tmp_path):
    tool = ReadEvidenceTool(EvidenceStore(tmp_path, "task", "main"))

    result = await tool.run(
        ToolContext(cwd=tmp_path), evidence_id="bad", offset=0, limit=10,
    )

    assert result.is_error


def test_read_evidence_remains_visible_under_skill_whitelist(tmp_path):
    registry = ToolRegistry()
    registry.register(ReadEvidenceTool(EvidenceStore(tmp_path, "task", "main")))

    specs = registry.specs_filtered(allowed=frozenset({"skill"}))

    assert [spec.name for spec in specs] == ["read_evidence"]


def record_evidence(store, tmp_path, call_id="call-1"):
    snap = capture_repository(tmp_path)
    return store.record_tool_result(
        ToolCallDone(call_id, "read_file", {"path": "example.py"}),
        ToolResult("文件原文"), before=snap, after=snap,
    )


async def test_resolve_returns_canonical_ids_and_sources_without_new_records(
    tmp_path,
):
    store = EvidenceStore(tmp_path, "task", "main")
    ref = record_evidence(store, tmp_path)
    before = {p.name: p.read_bytes() for p in store.directory.glob("*.json")}
    registry = ToolRegistry()
    registry.register(ReadEvidenceTool(store))
    result = await registry.execute(ToolContext(cwd=tmp_path), "read_evidence", {
        "operation": "resolve", "evidence_ids": [ref.id[:11], ref.id],
    })
    assert not result.is_error, result.content
    data = json.loads(result.content)
    assert data["ready"] is True
    assert data["evidence_ids"] == [ref.id]
    assert data["resolved"][0] == {
        "requested": ref.id[:11], "evidence_id": ref.id,
        "tool": "read_file", "call_id": "call-1",
    }
    assert "文件原文" not in result.content
    assert {p.name: p.read_bytes() for p in store.directory.glob("*.json")} == before


async def test_resolve_does_not_guess_ambiguous_or_misspelled_ids(
    tmp_path, monkeypatch,
):
    from uuid import UUID

    ids = iter([UUID("12345678" + "0" * 24), UUID("12345678" + "1" * 24)])
    monkeypatch.setattr("mewcode.context.evidence.uuid4", lambda: next(ids))
    store = EvidenceStore(tmp_path, "task", "main")
    first = record_evidence(store, tmp_path, "call-1")
    second = record_evidence(store, tmp_path, "call-2")
    result = await ReadEvidenceTool(store).run(
        ToolContext(cwd=tmp_path), operation="resolve",
        evidence_ids=["ev-12345678", first.id + "7", "ev-ffffffff"],
    )
    assert result.is_error
    data = json.loads(result.content)
    assert data["ready"] is False and data["evidence_ids"] == []
    assert [r["status"] for r in data["unresolved"]] == [
        "ambiguous", "invalid", "not_found",
    ]
    assert data["unresolved"][0]["candidates"] == [first.id, second.id]


async def test_resolve_uses_current_store_and_only_explicit_shared_sources(
    tmp_path,
):
    fallback = EvidenceStore(tmp_path, "old-task", "main")
    current = EvidenceStore(tmp_path, "current-task", "main")
    child = EvidenceStore(tmp_path, "current-task", "child")
    old = record_evidence(fallback, tmp_path)
    own = record_evidence(current, tmp_path)
    shared = record_evidence(child, tmp_path, "shared-call")
    hidden = record_evidence(child, tmp_path, "hidden-call")
    ctx = ToolContext(cwd=tmp_path, evidence_store=current,
                      evidence_sources={shared.id: child})
    result = await ReadEvidenceTool(fallback).run(
        ctx, operation="resolve",
        evidence_ids=[own.id[:11], shared.id[:11], old.id, hidden.id],
    )
    data = json.loads(result.content)
    assert data["evidence_ids"] == [own.id, shared.id]
    assert [r["requested"] for r in data["unresolved"]] == [old.id, hidden.id]


@pytest.mark.parametrize("arguments", [
    {"operation": "resolve"},
    {"operation": "resolve", "evidence_id": "ev-12345678"},
    {"operation": "read", "evidence_ids": ["ev-12345678"]},
])
async def test_evidence_operations_validate_their_own_arguments(
    tmp_path, arguments,
):
    registry = ToolRegistry()
    registry.register(ReadEvidenceTool(EvidenceStore(tmp_path, "task", "main")))
    result = await registry.execute(ToolContext(cwd=tmp_path), "read_evidence",
                                    arguments)
    assert result.is_error
