"""WorktreeManager：worktree 全生命周期 + 初始化 + 清扫 + session 状态。

落位 `.mewcode/worktrees/<flat_slug>/`、分支 `wt/<flat_slug>`。
不 chdir——进出只改 ctx.cwd；所有 fs/git 失败降级为警告文本。
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from mewcode.worktree import git
from mewcode.worktree.names import AGENT_PREFIX, validate_name

if TYPE_CHECKING:
    from mewcode.tools.base import ToolContext

BASE_DIR = ".mewcode/worktrees"
_SESSION = ".session"
_AGENT_RE = re.compile(rf"^{AGENT_PREFIX}[0-9a-f]{{7}}$")
_REMOVE_SETTLE_MS = 0.1  # git lockfile 竞态让位（经验值）
_COPY_LOCAL = ("hooks.local.yaml", "rules.local.yaml")  # .mewcode 本地配置


@dataclass
class WorktreeCfg:
    """worktree 行为配置（config.worktrees 映射过来）。"""

    link_dirs: tuple[str, ...] = ()   # 软链大型依赖目录名单
    max_age_hours: float = 24.0       # sweep 过期阈值


@dataclass
class WorktreeManager:
    """构造即可能失败（非 git 仓库）——由 caller 用 create() 工厂降级。"""

    root: Path                       # 仓库根
    cfg: WorktreeCfg = field(default_factory=WorktreeCfg)
    warn: "Callable[[str], None] | None" = None   # stderr 警告通道
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @classmethod
    async def create(
        cls, cwd: Path, cfg: "WorktreeCfg | None" = None,
        warn=None,
    ) -> "WorktreeManager | None":
        """工厂：非 git 仓库 → None（调用方降级，不阻塞启动）。"""
        root = await git.repo_root(cwd)
        if root is None:
            return None
        return cls(root, cfg or WorktreeCfg(), warn)

    @property
    def base(self) -> Path:
        return self.root / BASE_DIR

    def path_for(self, flat_slug: str) -> Path:
        return self.base / flat_slug

    def _warn(self, msg: str) -> None:
        if self.warn:
            self.warn(msg)

    # ---- session 状态 ----

    def _session_file(self) -> Path:
        return self.base / _SESSION

    def write_session(self, name: str | None) -> None:
        f = self._session_file()
        try:
            if name:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(name, encoding="utf-8")
            elif f.exists():
                f.unlink()
        except OSError:
            pass

    def read_session(self) -> Path | None:
        """活跃 worktree 路径；目录失效则清文件返 None。"""
        f = self._session_file()
        try:
            name = f.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        p = self.path_for(name) if name else None
        if p is not None and git.is_worktree(p):
            return p
        if f.exists():  # 失效自动清空
            try:
                f.unlink()
            except OSError:
                pass
        return None

    # ---- 生命周期 ----

    async def ensure(self, name: str) -> tuple[Path | None, str]:
        """校验 → 快速恢复（纯 fs）→ 创建+初始化。返回 (path|None, err)。"""
        flat, err = validate_name(name)
        if flat is None:
            return None, err
        wt = self.path_for(flat)
        async with self._lock:
            # 快速恢复：目录+git 指针在 → 零 git 调用
            if git.is_worktree(wt):
                return wt, ""
            code, _, e = await git._git(
                self.root, "worktree", "add", "-B", f"wt/{flat}", str(wt)
            )
            if code != 0:
                return None, f"worktree 创建失败: {e[-200:]}"
            await self._exclude()
            await self._init_env(wt)
        return wt, ""

    async def _exclude(self) -> None:
        """`.git/info/exclude` 幂等写入 worktree 目录行。"""
        try:
            ex = self.root / ".git" / "info" / "exclude"
            line = ".mewcode/worktrees/"
            if ex.exists() and line in ex.read_text(encoding="utf-8"):
                return
            ex.parent.mkdir(parents=True, exist_ok=True)
            with ex.open("a", encoding="utf-8") as fp:
                fp.write(f"\n{line}\n")
        except OSError as e:
            self._warn(f"worktree exclude 写入失败: {e}")

    async def _init_env(self, wt: Path) -> None:
        """创建后初始化（全 best-effort）：软链依赖 / include 复制 /
        hooks 继承 / .mewcode 本地配置。"""
        await self._link_dirs(wt)
        await self._copy_included(wt)
        await self._hooks_path(wt)
        await self._copy_local_cfg(wt)

    async def _link_dirs(self, wt: Path) -> None:
        for d in self.cfg.link_dirs:
            src = self.root / d
            dst = wt / d
            if not src.is_dir() or dst.exists():
                continue
            try:
                os.symlink(src, dst, target_is_directory=True)
            except OSError:
                # Windows 无特权 → junction 回落；仍失败只警告
                if sys.platform == "win32":
                    r = subprocess.run(
                        ["cmd", "/c", "mklink", "/J", str(dst), str(src)],
                        capture_output=True,
                    )
                    if r.returncode == 0:
                        continue
                self._warn(f"worktree 软链 {d} 失败（跳过）")

    async def _copy_included(self, wt: Path) -> None:
        """`.worktreeInclude`：逐行相对路径/glob，从主仓复制进 wt。"""
        inc = self.root / ".worktreeInclude"
        if not inc.is_file():
            return
        try:
            pats = [
                ln.strip() for ln in inc.read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.startswith("#")
            ]
        except OSError:
            return
        for pat in pats:
            try:
                for src in self.root.glob(pat):
                    if not src.is_file():
                        continue
                    rel = src.relative_to(self.root)
                    dst = wt / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
            except OSError as e:
                self._warn(f"worktree 复制 {pat} 失败（跳过）: {e}")

    async def _hooks_path(self, wt: Path) -> None:
        """主仓配了自定义 core.hooksPath → wt 同步（默认共享不用动）。"""
        code, hp, _ = await git._git(self.root, "config", "core.hooksPath")
        if code != 0 or not hp:
            return
        hp_abs = str((self.root / hp).resolve()) \
            if not os.path.isabs(hp) else hp
        code, _, e = await git._git(
            wt, "config", "core.hooksPath", hp_abs
        )
        if code != 0:
            self._warn(f"worktree hooksPath 配置失败（跳过）: {e}")

    async def _copy_local_cfg(self, wt: Path) -> None:
        """`.mewcode/` 本地配置（hooks.local/rules.local）复制进 wt。"""
        for f in _COPY_LOCAL:
            src = self.root / ".mewcode" / f
            if src.is_file():
                dst = wt / ".mewcode" / f
                try:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                except OSError as e:
                    self._warn(f"worktree 复制 {f} 失败（跳过）: {e}")

    # ---- enter/exit（改 ctx，不 chdir） ----

    async def enter(self, ctx: "ToolContext", name: str) -> str:
        if ctx.worktree is not None:
            return "已在 worktree 中，先 worktree_exit 再进新的"
        wt, err = await self.ensure(name)
        if wt is None:
            return err
        ctx.worktree_root = ctx.cwd
        ctx.cwd = wt
        ctx.worktree = wt
        self.write_session(f"{wt.name}")
        return f"已进入 worktree: {wt}"

    def exit(self, ctx: "ToolContext") -> str:
        if ctx.worktree is None:
            return "当前不在 worktree 中"
        ctx.cwd = ctx.worktree_root or ctx.cwd
        ctx.worktree = None
        ctx.worktree_root = None
        self.write_session(None)
        return f"已退出 worktree，cwd 恢复 {ctx.cwd}"

    # ---- remove + finalize + sweep ----

    async def _is_dirty(self, wt: Path) -> bool:
        """dirty 判定：status --porcelain 剔除 link_dirs 软链的 ?? 行。

        Windows junction 被 git 视为文件（`?? node_modules` 无尾斜杠），
        `.gitignore` 的 `node_modules/` 目录模式挡不住——link_dirs 白名单
        在此精确豁免。
        """
        code, out, _ = await git._git(wt, "status", "--porcelain")
        if code != 0:
            return True  # 无法确认干净时保留，不能据查询失败执行删除。
        if not out:
            return False
        if not self.cfg.link_dirs:
            return True
        links = tuple(
            d.replace("\\", "/").rstrip("/") for d in self.cfg.link_dirs
        )
        for line in out.splitlines():
            if line.startswith("??"):
                p = line[3:].strip().strip('"')
                if any(p == d or p.startswith(d + "/") for d in links):
                    continue  # 软链目录本身，不算变更
            return True
        return False

    async def _unmerged_count(self, wt: Path) -> int | None:
        """对比主目录当前提交；查询失败返回未知，含 detached HEAD 场景。"""
        code, base, _ = await git._git(
            self.root, "rev-parse", "--verify", "HEAD",
        )
        if code != 0 or not base:
            return None
        code, count, _ = await git._git(
            wt, "rev-list", "--count", f"{base}..HEAD",
        )
        if code != 0 or not count.isdigit():
            return None
        return int(count)

    async def remove(self, name: str, force: bool = False) -> str:
        flat, err = validate_name(name)
        if flat is None:
            return err
        wt = self.path_for(flat)
        async with self._lock:
            if not git.is_worktree(wt):
                return f"worktree 不存在: {flat}"
            if not force:
                if await self._is_dirty(wt):
                    return (
                        f"拒绝删除 {flat}：有未提交变更"
                        "（用 force=true 强制）"
                    )
                n = await self._unmerged_count(wt)
                if n is None:
                    return f"拒绝删除 {flat}：无法确认提交是否已合并"
                if n > 0:
                    return (
                        f"拒绝删除 {flat}：有 {n} 个未合并 commit"
                        "（用 force=true 强制）"
                    )
            await asyncio.sleep(_REMOVE_SETTLE_MS)  # lockfile 竞态让位
            code, _, e = await git._git(
                self.root, "worktree", "remove", "--force", str(wt)
            )
            if code != 0:
                return f"worktree 删除失败: {e[-200:]}"
            await git._git(self.root, "branch", "-D", f"wt/{flat}")
        return f"已删除 worktree {flat}（含分支 wt/{flat}）"

    async def finalize(self, wt: Path) -> str:
        """仅清理干净且提交已被主目录接收的 worktree；无法确认则保留。"""
        try:
            async with self._lock:
                await asyncio.sleep(_REMOVE_SETTLE_MS)
                if await self._is_dirty(wt):
                    return f"worktree 保留（有变更或状态未知）: {wt}"
                n = await self._unmerged_count(wt)
                if n is None:
                    return f"worktree 保留（无法确认提交是否已合并）: {wt}"
                if n > 0:
                    return (
                        f"worktree 保留（有 {n} 个未合并 commit）: {wt}\n"
                        f"分支 wt/{wt.name}；待主 Agent 检查、合并并验证。"
                    )
                code, _, error = await git._git(
                    self.root, "worktree", "remove", "--force", str(wt)
                )
                if code != 0:
                    return f"worktree 清理失败（保留）: {wt}（{error[-200:]}）"
                code, _, error = await git._git(
                    self.root, "branch", "-D", f"wt/{wt.name}",
                )
                if code != 0:
                    return (
                        f"worktree 目录已清理，分支 wt/{wt.name} 删除失败"
                        f"（保留）: {error[-200:]}"
                    )
            return f"worktree 已清理: {wt}"
        except Exception as e:
            return f"worktree 清理失败（保留）: {wt}（{e}）"

    async def sweep(self) -> int:
        """三层过滤清扫过期 agent-a<7hex> 目录。返回删除数。"""
        if not self.base.is_dir():
            return 0
        active = self.read_session()
        cutoff = time.time() - self.cfg.max_age_hours * 3600
        removed = 0
        for p in self.base.iterdir():
            if not p.is_dir() or not _AGENT_RE.match(p.name):
                continue                                # 层1：只碰自动建的
            try:
                if p.stat().st_mtime > cutoff:
                    continue                            # 层2：超龄
            except OSError:
                continue
            if active is not None and p == active:
                continue                                # session 活跃豁免
            if await self._is_dirty(p):                 # 层3：clean 才清
                continue
            n = await self._unmerged_count(p)
            if n is None or n > 0:
                continue
            async with self._lock:
                code, _, _ = await git._git(
                    self.root, "worktree", "remove", "--force", str(p)
                )
                if code == 0:
                    await git._git(
                        self.root, "branch", "-D", f"wt/{p.name}"
                    )
                    removed += 1
        return removed
