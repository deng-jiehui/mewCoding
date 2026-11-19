"""worktree 三件工具：主 Agent 进出/删除独立工作目录。

不 chdir——enter 只改 ctx.cwd（worktree_root 记恢复点），工具调用全走
显式 cwd。remove 走 Manager 的变更保护语义。
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from mewcode.tools.base import Tool, ToolContext, ToolResult
from mewcode.worktree.manager import WorktreeManager


class _EnterParams(BaseModel):
    name: str = Field(description="worktree 名（允许 / 嵌套，落盘扁平化）")


class _RemoveParams(BaseModel):
    name: str
    force: bool = Field(
        default=False, description="有未提交/未推送变更时仍强制删除"
    )


def _no_mgr() -> ToolResult:
    return ToolResult(
        "worktree 不可用（当前目录不是 git 仓库）", is_error=True
    )


class WorktreeEnterTool(Tool):
    name = "worktree_enter"
    description = (
        "创建（或快速恢复）并进入一个 git worktree 隔离工作目录"
        "（.mewcode/worktrees/<name>），之后所有工具调用都在该目录下进行。"
    )
    sandbox_path_param = None
    params_model = _EnterParams

    def __init__(self, manager: WorktreeManager | None) -> None:
        self._mgr = manager

    async def run(self, ctx: ToolContext, name: str) -> ToolResult:
        if self._mgr is None:
            return _no_mgr()
        msg = await self._mgr.enter(ctx, name)
        return ToolResult(
            msg, is_error=msg.startswith(("已在", "worktree 创建失败", "名称"))
        )


class WorktreeExitTool(Tool):
    name = "worktree_exit"
    description = "退出当前 worktree，cwd 恢复进入前的目录。"
    sandbox_path_param = None

    def __init__(self, manager: WorktreeManager | None) -> None:
        self._mgr = manager

    async def run(self, ctx: ToolContext) -> ToolResult:
        if self._mgr is None:
            return _no_mgr()
        msg = self._mgr.exit(ctx)
        return ToolResult(msg, is_error=msg.startswith("当前不在"))


class WorktreeRemoveTool(Tool):
    name = "worktree_remove"
    description = (
        "删除指定 worktree 及其分支；有未提交变更、未合并 commit 或检查失败时默认拒绝，"
        "force=true 强制。"
    )
    sandbox_path_param = None
    params_model = _RemoveParams

    def __init__(self, manager: WorktreeManager | None) -> None:
        self._mgr = manager

    async def run(
        self, ctx: ToolContext, name: str, force: bool = False
    ) -> ToolResult:
        if self._mgr is None:
            return _no_mgr()
        msg = await self._mgr.remove(name, force)
        return ToolResult(
            msg, is_error=not msg.startswith("已删除")
        )
