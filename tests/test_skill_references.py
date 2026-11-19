"""参考资源定位：模型可从任务目录外读取，旧 Skill 输出保持兼容。"""

from pathlib import Path

import pytest

from mewcode.skills.loader import load_body, parse_stub
from mewcode.tools.base import ToolContext
from mewcode.tools.file_tools import ReadFileTool
from mewcode.tools.registry import ToolRegistry


@pytest.mark.parametrize("mode", ["shared", "fork"])
async def test_rendered_resource_directory_locates_reference(tmp_path, mode):
    resources = tmp_path / "已安装 技能"
    references = resources / "references"
    references.mkdir(parents=True)
    (references / "index.md").write_text(
        "仅在需要时读取的参考内容", encoding="utf-8",
    )
    entry = resources / "SKILL.md"
    entry.write_text(
        "---\nname: example\ndescription: example\n"
        f"mode: {mode}\n---\n当前任务：{{{{args}}}}\n",
        encoding="utf-8",
    )
    skill = load_body(parse_stub(entry, "user", {"read_file"}))
    rendered = skill.render("修复")
    assert "仅在需要时读取的参考内容" not in rendered
    assert "当前任务：修复" in rendered
    header = rendered.splitlines()[0]
    assert header.startswith("Skill 资源根目录：")
    resource_root = Path(header.removeprefix("Skill 资源根目录："))
    assert resource_root.is_absolute()

    task_directory = tmp_path / "另外的项目"
    task_directory.mkdir()
    registry = ToolRegistry()
    registry.register(ReadFileTool())
    result = await registry.execute(
        ToolContext(cwd=task_directory), "read_file",
        {"path": str(resource_root / "references/index.md")},
    )
    assert not result.is_error
    assert "仅在需要时读取的参考内容" in result.content


def test_skill_without_references_preserves_rendered_output(tmp_path):
    entry = tmp_path / "legacy.md"
    entry.write_text(
        "---\nname: legacy\ndescription: legacy\n---\n任务：{{args}}\n",
        encoding="utf-8",
    )
    skill = load_body(parse_stub(entry, "builtin", set()))
    assert skill.render("旧调用") == "任务：旧调用\n"
