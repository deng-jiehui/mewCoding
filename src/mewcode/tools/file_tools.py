"""文件三件套：read_file / write_file / edit_file。"""

from __future__ import annotations

import os

from pydantic import BaseModel, Field, model_validator

from mewcode.providers.base import ToolSpec
from mewcode.tools.base import Tool, ToolContext, ToolResult
from mewcode.tools.definitions import (
    definition_edit,
    definitions,
    function_hint,
    guard_python,
    visible_functions,
)
from mewcode.tools.diagnostics import feedback, guard_imports, guard_method_edit
from mewcode.tools.registry import truncate
from mewcode.tools.source_page import page
from mewcode.tools.spans import ReadSpan, edit_exact, lf, newline
from mewcode.tools.workspace_io import WorkspaceFile, open_workspace_file
from mewcode.turn import MAX_SNAPSHOT_BYTES


def _is_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def _write_text(
    ctx: ToolContext,
    file: WorkspaceFile,
    content: str,
    before: bytes | None,
    *,
    line_range: tuple[int, int] | None = None,
) -> None:
    if (
        ctx.syntax_guard == "verified"
        and before is not None
        and file.path.suffix.lower() == ".py"
    ):
        guard_python(content, original=before)
        guard_imports(before, content)
        if line_range:
            guard_method_edit(before, content, *line_range)
    after = content.encode("utf-8")
    file.stream.seek(0)
    file.stream.write(after)
    file.stream.truncate()
    file.stream.flush()
    turn = ctx.turn
    if turn is None:
        return
    if max(len(before or b""), len(after)) <= MAX_SNAPSHOT_BYTES:
        turn.remember(file.root, file.path, before, after)
    else:
        turn.omit(file.root, file.path)


class ReadFileParams(BaseModel):
    path: str = Field(description="文件路径（相对启动目录或绝对）")
    offset: int = Field(default=1, description="起始行号（1 基），默认 1")
    limit: int | None = Field(default=None, description="最多读取行数")


class ReadFileTool(Tool):
    name = "read_file"
    description = (
        "读取文本文件内容，带行号返回（cat -n 风格）。"
        "大文件默认分页，offset 按实际行号定位，limit 显式限定行数。提纲仅供定位。"
        "读取文件内容首选本工具，不要用 run_command 执行 cat/type 等命令。"
    )
    params_model = ReadFileParams
    read_only = True

    async def run(
        self, ctx: ToolContext, path: str, offset: int = 1, limit: int | None = None
    ) -> ToolResult:
        try:
            with open_workspace_file(ctx.cwd, path) as file:
                p, data = file.path, file.stream.read()
        except FileNotFoundError:
            return ToolResult(f"文件不存在: {path}", is_error=True)
        except (OSError, ValueError, RuntimeError) as error:
            return ToolResult(str(error), is_error=True)
        if _is_binary(data):
            return ToolResult(f"二进制文件不支持读取: {p}", is_error=True)
        lines = data.decode("utf-8", errors="replace").splitlines()
        start = max(int(offset or 1) - 1, 0)
        ctx.read_spans.pop(p, None)
        if start >= len(lines) or (limit is not None and limit <= 0):
            if lines:
                return ToolResult(
                    f"offset 超出范围（文件共 {len(lines)} 行）", is_error=True
                )
            return ToolResult(f"{p}（空文件）")
        output, shown = page(p, lines, start, limit, compact=ctx.compact_reads)
        if shown and truncate(output) == output:
            if len(ctx.read_spans) >= 128:
                ctx.read_spans.pop(next(iter(ctx.read_spans)))
            complete = start == 0 and shown == len(lines) and p.suffix == ".py"
            ctx.read_spans[p] = ReadSpan.record(
                ctx.turn.id if ctx.turn else "",
                data,
                start + 1,
                start + shown,
                definitions=definitions(data) if complete else (),
                functions=visible_functions(data, start + 1, start + shown)
                if p.suffix == ".py"
                else (),
            )
        return ToolResult(output)


class WriteFileParams(BaseModel):
    path: str = Field(description="文件路径（相对启动目录或绝对）")
    content: str = Field(description="完整文件内容")


class WriteFileTool(Tool):
    name = "write_file"
    description = "写入文件（覆盖式），自动创建父目录。改已有文件请优先用 edit_file。"
    params_model = WriteFileParams

    async def run(self, ctx: ToolContext, path: str, content: str) -> ToolResult:
        try:
            with open_workspace_file(ctx.cwd, path, writable=True, create=True) as file:
                before = None
                if not file.created and (
                    ctx.turn is not None or ctx.syntax_guard == "verified"
                ):
                    before = file.stream.read(MAX_SNAPSHOT_BYTES + 1)
                eol = (
                    newline(before.decode("utf-8", errors="replace"))
                    if before
                    else os.linesep
                )
                _write_text(ctx, file, lf(content).replace("\n", eol), before)
                ctx.read_spans.pop(file.path, None)
                return ToolResult(
                    f"已写入 {file.path}（{len(content.encode('utf-8'))} 字节）"
                    + feedback(
                        file.path,
                        content,
                        before,
                        content,
                        verified=ctx.syntax_guard == "verified",
                    )
                )
        except (OSError, ValueError, RuntimeError) as error:
            return ToolResult(str(error), is_error=True)


def _validate_target(old_string, start_line, end_line):
    if old_string is not None:
        if not old_string or start_line is not None or end_line is not None:
            raise ValueError("原文和行号只能选一种。old_string 须非空。")
    elif (
        type(start_line) is not int
        or type(end_line) is not int
        or not 1 <= start_line <= end_line
    ):
        raise ValueError("请给出 old_string，或同时给出有效的 start_line 和 end_line。")


class EditFileParams(BaseModel):
    path: str = Field(description="文件路径（相对启动目录或绝对）")
    old_string: str | None = Field(
        default=None, description="精确替换的唯一原文。按行修改时省略"
    )
    new_string: str = Field(description="新内容，保留所需缩进。空字符串表示删除")
    start_line: int | None = Field(
        default=None, strict=True, ge=1, description="按行替换的起始行（从 1 开始）"
    )
    end_line: int | None = Field(
        default=None, strict=True, ge=1, description="按行替换的末行（包含）"
    )

    @model_validator(mode="before")
    @classmethod
    def reject_unresolved_target(cls, data):
        # 有效的定义选择在进入注册表前已变为路径与行号，不可忽略残留标签。
        if isinstance(data, dict) and "target" in data:
            raise ValueError(
                "未解析的 target，未写入。请按当前工具参数定位，不要混用定义标签和路径。"
            )
        return data

    @model_validator(mode="after")
    def valid_target(self):
        _validate_target(self.old_string, self.start_line, self.end_line)
        return self


class EditFileTool(Tool):
    name = "edit_file"
    description = (
        "修改文件，必须先用 read_file 读取。两种定位方式二选一："
        "提供唯一匹配的 old_string，或用 start_line 和 end_line 替换已读整行。"
        "按行编辑要求文件自最近一次直接读取后未变化。"
    )
    params_model = EditFileParams

    def action_spec(
        self,
        ctx: ToolContext,
        *,
        prefer_lines: bool = False,
        allow_definition: bool = True,
    ) -> ToolSpec:
        """本地结构化选择每轮只暴露一种定位格式，实际写入仍走同一校验与授权。"""
        if allow_definition and not prefer_lines and (selected := definition_edit(ctx)):
            return selected
        turn = ctx.turn.id if ctx.turn else ""
        ranges = [span for span in ctx.read_spans.values() if span.turn_id == turn]
        props = {"path": {"type": "string", "description": "目标文件路径"}}
        if ranges:
            # 模型看到当前批次可能的行号上下限，执行时仍需核对单个文件的最新版本和范围。
            bounds = {
                "type": "integer",
                "minimum": min(span.first for span in ranges),
                "maximum": max(span.last for span in ranges),
            }
            props.update(
                start_line={**bounds, "description": "原文件首行号"},
                end_line={**bounds, "description": "原文件末行号，包含该行"},
            )
            how = (
                "按该文件最近一次 read_file 显示的原文件行号替换整行，包含首末行。"
                "新内容可有更多行，不要据此增大 end_line。"
            )
            if prefer_lines:
                how += "用户限定一行，start_line 与 end_line 选同一行，new_string 只写该行。"
            else:
                how += function_hint(ctx)
        else:
            props["old_string"] = {"type": "string", "description": "唯一匹配的原文"}
            how = "先读取文件，给出唯一匹配的 old_string。"
        props["new_string"] = {
            "type": "string",
            "description": "替换内容保留缩进，不带行号前缀",
        }
        return ToolSpec(
            self.name,
            how + "仅修改必要范围。文件有变化时需重新读取。",
            {
                "type": "object",
                "properties": props,
                "required": list(props),
                "additionalProperties": False,
            },
        )

    async def run(
        self,
        ctx: ToolContext,
        path: str,
        old_string: str | None = None,
        new_string: str | None = None,
        start_line: int | None = None,
        end_line: int | None = None,
    ) -> ToolResult:
        try:
            _validate_target(old_string, start_line, end_line)
            if not isinstance(new_string, str):
                return ToolResult("缺少 new_string", is_error=True)
            with open_workspace_file(ctx.cwd, path, writable=True) as file:
                before = file.stream.read()
                if old_string is not None:
                    try:
                        updated = edit_exact(
                            before.decode("utf-8"), old_string, new_string
                        )
                    except ValueError as error:
                        return ToolResult(
                            f"{error} 请用 read_file 确认原文。整行替换可改传 start_line、end_line 和 new_string，省略 old_string。",
                            is_error=True,
                        )
                else:
                    span = ctx.read_spans.get(file.path)
                    if span is None:
                        raise ValueError(
                            "请先用 read_file 直接读取完整的目标行，过长时用 offset 和 limit 分段。"
                        )
                    if (
                        ctx.visible_reads is not None
                        and ctx.visible_reads.get(file.path) != span
                    ):
                        raise ValueError(
                            "同批读取结果尚未交给模型。请核对本次回执中的版本和范围后再编辑。"
                        )
                    updated = span.replace(
                        ctx.turn.id if ctx.turn else "",
                        before,
                        start_line,
                        end_line,
                        new_string,
                    )
                    if ctx.syntax_guard == "definition" and any(
                        (first, last) == (start_line, end_line)
                        for _, first, last in span.definitions
                    ):
                        guard_python(updated)
                if before == updated.encode("utf-8"):
                    return ToolResult(
                        "替换前后内容相同，无变化。不要重复相同替换。"
                        "若此处已满足要求，请核对其他调用处或进行获准的检查。",
                        is_error=True,
                    )
                _write_text(
                    ctx,
                    file,
                    updated,
                    before,
                    line_range=(start_line, end_line)
                    if start_line is not None and end_line is not None
                    else None,
                )
                ctx.read_spans.pop(file.path, None)
                return ToolResult(
                    f"已更新 {file.path}"
                    + feedback(
                        file.path,
                        updated,
                        before,
                        new_string,
                        verified=ctx.syntax_guard == "verified",
                    )
                )
        except FileNotFoundError:
            return ToolResult(f"文件不存在: {path}", is_error=True)
        except (OSError, ValueError, RuntimeError) as error:
            return ToolResult(str(error), is_error=True)
