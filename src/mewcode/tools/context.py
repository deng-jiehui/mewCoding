"""Phase 14 T3 上下文证据工具。"""

from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from mewcode.context.evidence import EvidenceStore
from mewcode.tools.base import Tool, ToolContext, ToolResult


class ReadEvidenceParams(BaseModel):
    evidence_id: str | None = Field(default=None, description="read 时的完整证据 ID")
    offset: int = Field(default=0, ge=0, description="字符起始位置")
    limit: int = Field(default=4000, ge=1, le=12000, description="最多读取字符数")
    operation: Literal["read", "resolve"] = Field(
        default="read", description="read 读取原文；resolve 批量生成完整引用 ID",
    )
    evidence_ids: list[str] = Field(
        default_factory=list, max_length=20,
        description="resolve 时提交完整 ID 或 ev- 加至少 8 位十六进制的唯一前缀",
    )

    @model_validator(mode="after")
    def check_operation(self):
        if self.operation == "read":
            if not self.evidence_id or self.evidence_ids:
                raise ValueError("read 需要 evidence_id，不接受 evidence_ids")
        elif self.evidence_id is not None or not self.evidence_ids:
            raise ValueError("resolve 需要非空 evidence_ids，不接受 evidence_id")
        return self


class ReadEvidenceTool(Tool):
    name = "read_evidence"
    description = (
        "按证据 ID 分段读取早前工具结果。只返回受控长度的原文片段，"
        "版本过期时会标记 validity=stale。"
        "引用前可用 operation=resolve、evidence_ids=[完整ID或唯一前缀]，"
        "批量返回可直接复制的完整 evidence_ids 与来源；歧义或拼错不会自动修补。"
    )
    params_model = ReadEvidenceParams
    read_only = True
    is_system_tool = True
    sandbox_path_param = None

    def __init__(self, store: EvidenceStore) -> None:
        self._store = store

    async def run(
        self, ctx: ToolContext, evidence_id: str | None = None, offset: int = 0,
        limit: int = 4000, operation: str = "read",
        evidence_ids: list[str] | None = None,
    ) -> ToolResult:
        if operation == "resolve":
            return self._resolve(ctx, evidence_ids or [])
        try:
            store = ctx.evidence_store or self._store
            if ctx.evidence_sources and evidence_id in ctx.evidence_sources:
                store = ctx.evidence_sources[evidence_id]
            result = store.read_slice(
                evidence_id, offset=offset, limit=limit, cwd=ctx.cwd,
            )
        except (OSError, ValueError) as exc:
            return ToolResult(f"读取证据失败: {exc}", is_error=True)
        return ToolResult(json.dumps(
            result.model_dump(mode="json"), ensure_ascii=False,
        ))

    def _resolve(self, ctx: ToolContext, requested: list[str]) -> ToolResult:
        """只查当前存储与显式共享 ID，不读取未授权 Agent 的目录。"""
        store = ctx.evidence_store or self._store
        sources = {
            path.stem: store for path in store.directory.glob("ev-*.json")
            if re.fullmatch(r"ev-[0-9a-f]{32}", path.stem)
        }
        sources.update(ctx.evidence_sources or {})
        resolved, unresolved, ids = [], [], []
        for prefix in requested:
            if not re.fullmatch(r"ev-[0-9a-f]{8,32}", prefix):
                unresolved.append({"requested": prefix, "status": "invalid"})
                continue
            matches = sorted(ident for ident in sources
                             if ident.startswith(prefix))
            if len(matches) != 1:
                unresolved.append({
                    "requested": prefix,
                    "status": "ambiguous" if matches else "not_found",
                    "candidates": matches,
                })
                continue
            ident = matches[0]
            try:
                ref = sources[ident].read_evidence(ident).ref
            except (OSError, ValueError) as exc:
                unresolved.append({"requested": prefix, "status": "unavailable",
                                   "reason": str(exc)})
                continue
            resolved.append({"requested": prefix, "evidence_id": ref.id,
                             "tool": ref.tool_name, "call_id": ref.call_id})
            if ref.id not in ids:
                ids.append(ref.id)
        return ToolResult(json.dumps({
            "ready": bool(requested) and not unresolved,
            "evidence_ids": ids, "resolved": resolved,
            "unresolved": unresolved,
        }, ensure_ascii=False), is_error=not requested or bool(unresolved))
