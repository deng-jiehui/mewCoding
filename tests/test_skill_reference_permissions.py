"""Skill 参考读取必须经过真实权限管线，并随激活态撤销。"""

import asyncio

import pytest

from mewcode.config import Config
from mewcode.conversation import Conversation
from mewcode.permission.engine import PermissionEngine
from mewcode.permission.rules import Rule
from mewcode.providers.base import (
    Done, Provider, TextDelta, ToolCallDone, ToolResultBlock,
)
from mewcode.skills.loader import parse_stub
from mewcode.skills.manager import SkillManager
from mewcode.tools.base import ToolContext
from mewcode.tools.file_tools import EditFileTool, ReadFileTool, WriteFileTool
from mewcode.tools.registry import ToolRegistry


def approve(tool, detail):
    future = asyncio.get_running_loop().create_future()
    future.set_result("y")
    return future


def environment(tmp_path, provider=None, mode="shared"):
    task = tmp_path / "项目"
    task.mkdir()
    registry = ToolRegistry()
    for tool in (ReadFileTool(), WriteFileTool(), EditFileTool()):
        registry.register(tool)
    known = {spec.name for spec in registry.specs()}
    index = {}
    for name, skill_mode in (("example", mode), ("other", "shared")):
        root = tmp_path / "安装目录" / name
        (root / "references").mkdir(parents=True)
        (root / "references/index.md").write_text("参考内容", encoding="utf-8")
        entry = root / "SKILL.md"
        entry.write_text(
            "---\n" + f"name: {name}\ndescription: example\n"
            f"mode: {skill_mode}\n---\n正文\n", encoding="utf-8",
        )
        index[name] = parse_stub(entry, "user", known)
    config = Config(
        protocol="openai", model="local", base_url="unused", api_key="unused",
        session_persist=False,
    )
    manager = SkillManager(
        registry, config, lambda config: provider, Conversation(),
        index, [], known,
    )
    ctx = ToolContext(
        cwd=task, permission=PermissionEngine(task, mode="permissive"),
        permission_ask=approve,
    )
    return manager, registry, ctx, index["example"].source.parent


async def test_external_reference_requires_activation_and_clear_revokes(
    tmp_path,
):
    manager, registry, ctx, root = environment(tmp_path)
    args = {"path": str(root / "references/index.md")}
    denied = await registry.execute(ctx, "read_file", args)
    assert denied.is_error and "沙箱" in denied.content
    skill, _ = await manager.activate("example", ctx=ctx)
    assert skill is not None
    allowed = await registry.execute(ctx, "read_file", args)
    assert not allowed.is_error and "参考内容" in allowed.content
    manager.clear_active()
    denied = await registry.execute(ctx, "read_file", args)
    assert denied.is_error and "沙箱" in denied.content


@pytest.mark.parametrize("relative", [
    "SKILL.md", "references/../SKILL.md", "../other/references/index.md",
])
async def test_activation_does_not_grant_other_resources(tmp_path, relative):
    manager, registry, ctx, root = environment(tmp_path)
    await manager.activate("example", ctx=ctx)
    result = await registry.execute(
        ctx, "read_file", {"path": str(root / relative)},
    )
    assert result.is_error and "沙箱" in result.content


@pytest.mark.parametrize("tool,extra", [
    ("write_file", {"content": "覆盖"}),
    ("edit_file", {"old_string": "参考内容", "new_string": "覆盖"}),
])
async def test_reference_grant_is_read_only(tmp_path, tool, extra):
    manager, registry, ctx, root = environment(tmp_path)
    await manager.activate("example", ctx=ctx)
    path = root / "references/index.md"
    result = await registry.execute(ctx, tool, {"path": str(path), **extra})
    assert result.is_error and "沙箱" in result.content
    assert path.read_text(encoding="utf-8") == "参考内容"


@pytest.mark.parametrize("gate,reason", [
    ("deny", "规则"), ("strict", "strict"), ("ask", "用户拒绝"),
    ("whitelist", "白名单"), ("hook", "hook"),
])
async def test_reference_grant_preserves_existing_gates(
    tmp_path, gate, reason,
):
    manager, registry, ctx, root = environment(tmp_path)
    await manager.activate("example", ctx=ctx)
    if gate == "deny":
        ctx.permission.rules.add_session(
            Rule("deny", "read_file", "*", "session"),
        )
    elif gate == "strict":
        ctx.permission.mode = "strict"
    elif gate == "ask":
        ctx.permission.mode = "default"

        def refuse(tool, detail):
            future = asyncio.get_running_loop().create_future()
            future.set_result("n")
            return future

        ctx.permission_ask = refuse
    elif gate == "whitelist":
        ctx.allowed_tools = frozenset({"write_file"})
    else:
        class DenyHook:
            async def tool_pre(self, *args):
                return "禁止读取"

        ctx.hooks = DenyHook()
    result = await registry.execute(
        ctx, "read_file", {"path": str(root / "references/index.md")},
    )
    assert result.is_error and reason in result.content


async def test_reference_symlink_cannot_escape(tmp_path):
    manager, registry, ctx, root = environment(tmp_path)
    outside = tmp_path / "未授权.md"
    outside.write_text("外部内容", encoding="utf-8")
    link = root / "references/link.md"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("当前系统不允许创建符号链接")
    await manager.activate("example", ctx=ctx)
    result = await registry.execute(ctx, "read_file", {"path": str(link)})
    assert result.is_error and "沙箱" in result.content


async def test_granted_root_cannot_be_redirected_after_activation(tmp_path):
    manager, registry, ctx, root = environment(tmp_path)
    await manager.activate("example", ctx=ctx)
    references = root / "references"
    references.rename(root / "original-references")
    outside = tmp_path / "外部目录"
    outside.mkdir()
    (outside / "index.md").write_text("外部内容", encoding="utf-8")
    try:
        references.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("当前系统不允许创建符号链接")
    result = await registry.execute(
        ctx, "read_file", {"path": str(references / "index.md")},
    )
    assert result.is_error and "沙箱" in result.content


async def test_missing_skill_revokes_its_reference_scope(tmp_path):
    manager, registry, ctx, root = environment(tmp_path)
    await manager.activate("example", ctx=ctx)
    (root / "SKILL.md").unlink()
    skill, _ = await manager.activate("example", ctx=ctx)
    assert skill is None
    result = await registry.execute(
        ctx, "read_file", {"path": str(root / "references/index.md")},
    )
    assert result.is_error and "沙箱" in result.content


class ReferenceProvider(Provider):
    def __init__(self, paths):
        self.paths = paths
        self.results = {}

    async def stream(self, messages, *, system=None, tools=None):
        self.results = {
            block.tool_use_id: block for message in messages
            if isinstance(message.content, list) for block in message.content
            if isinstance(block, ToolResultBlock)
        }
        if not self.results:
            for ident, path in self.paths.items():
                yield ToolCallDone(ident, "read_file", {"path": str(path)})
            yield Done("tool_use", None)
        else:
            yield TextDelta("参考检查完成")
            yield Done("end_turn", None)


async def test_real_skill_fork_reads_only_its_own_references(tmp_path):
    paths = {}
    provider = ReferenceProvider(paths)
    manager, registry, ctx, root = environment(tmp_path, provider, mode="fork")
    other = root.parent / "other/references/index.md"
    paths.update(own=root / "references/index.md", other=other)
    await manager.activate("other", ctx=ctx)
    skill, _ = await manager.activate("example", ctx=ctx)
    result = await manager.run_fork(skill, "读取参考", ctx)
    assert "参考检查完成" in result
    assert not provider.results["own"].is_error
    assert "参考内容" in provider.results["own"].content
    assert provider.results["other"].is_error
    assert "沙箱" in provider.results["other"].content
    parent_result = await registry.execute(
        ctx, "read_file", {"path": str(paths["own"])},
    )
    assert parent_result.is_error and "沙箱" in parent_result.content
