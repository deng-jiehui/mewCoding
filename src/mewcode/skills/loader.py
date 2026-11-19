"""Skill 加载：三级目录扫描（stage1 索引）+ 按需正文/专属工具加载（stage2）。

扫描只解析 frontmatter——正文与专属工具实现延迟到 activate 才读盘。
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from mewcode.skills.version import read_resources, resource_version

from mewcode.skills.model import (
    ScriptTool,
    Skill,
    SkillParseError,
    SkillStub,
)

_VALID_MODES = ("shared", "fork")


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """`---` 围栏拆分 (meta dict, body)；坏格式抛 SkillParseError。"""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip() != "---":
        raise SkillParseError("缺少 --- frontmatter 围栏")
    close = next(
        (i for i, ln in enumerate(lines[1:], 1) if ln.rstrip() == "---"),
        None,
    )
    if close is None:
        raise SkillParseError("frontmatter 未闭合")
    meta = yaml.safe_load("".join(lines[1:close]))
    if not isinstance(meta, dict):
        raise SkillParseError("frontmatter 不是 YAML 映射")
    return meta, "".join(lines[close + 1:])


def _iter_entries(root: Path) -> list[Path]:
    """根下的 skill 入口：*.md 文件 + 含 SKILL.md 的子目录。"""
    out = []
    for p in sorted(root.iterdir()):
        if p.is_file() and p.suffix == ".md":
            out.append(p)
        elif p.is_dir() and (p / "SKILL.md").is_file():
            out.append(p / "SKILL.md")
    return out


def _dir_tool_names(skill_dir: Path) -> tuple[str, ...]:
    """目录型专属工具名：tools/*.json 的文件名即工具名。"""
    tdir = skill_dir / "tools"
    if not tdir.is_dir():
        return ()
    return tuple(p.stem for p in sorted(tdir.glob("*.json")))


def parse_stub(
    md_path: Path, layer: str, known_tools: set[str]
) -> SkillStub:
    """frontmatter → SkillStub；校验失败抛 SkillParseError（该文件禁用）。"""
    meta, _ = parse_frontmatter(md_path.read_text(encoding="utf-8"))
    name = str(meta.get("name") or "").strip().lower()
    desc = str(meta.get("description") or "").strip()
    if not name:
        raise SkillParseError("缺少必填字段 name")
    if not desc:
        raise SkillParseError("缺少必填字段 description")
    mode = str(meta.get("mode") or "shared").lower()
    if mode not in _VALID_MODES:
        raise SkillParseError(f"mode 非法: {mode}（须为 shared|fork）")

    prepare = meta.get("prepare")
    if prepare is not None:
        if not isinstance(prepare, str) or not prepare.strip():
            raise SkillParseError("prepare 须为相对路径的 Python 脚本")
        script = Path(prepare)
        if (
            bool(script.anchor) or script.suffix != ".py"
            or ".." in script.parts or "\\" in prepare or ":" in prepare
        ):
            raise SkillParseError("prepare 须为资源目录内的相对 .py 路径")

    dir_tools = (
        _dir_tool_names(md_path.parent)
        if md_path.name == "SKILL.md"
        else ()
    )
    clash = [t for t in dir_tools if t in known_tools]
    if clash:
        raise SkillParseError(f"专属工具与内置撞名: {', '.join(clash)}")

    tools = tuple(str(t) for t in (meta.get("tools") or []))
    valid = known_tools | set(dir_tools)
    unknown = [t for t in tools if t not in valid]
    if unknown:
        raise SkillParseError(f"白名单含未知工具: {', '.join(unknown)}")

    return SkillStub(
        name=name, desc=desc, source=md_path, layer=layer,
        mtime=md_path.stat().st_mtime,
        tools=tools, mode=mode,
        history=int(meta.get("history") or 0),
        model=meta.get("model") or None,
        dir_tools=dir_tools,
        prepare=prepare,
    )


def scan_layers(
    roots: list[tuple[str, Path]],
    known_tools: set[str],
) -> tuple[dict[str, SkillStub], list[str]]:
    """roots 按优先级从高到低传；同名高层先占坑。

    返回 (index, errors)：坏文件跳过记入 errors，不阻断整体。
    """
    index: dict[str, SkillStub] = {}
    errors: list[str] = []
    for layer, root in roots:
        if not root.is_dir():
            continue
        for md in _iter_entries(root):
            try:
                stub = parse_stub(md, layer, known_tools)
            except (SkillParseError, OSError) as e:
                errors.append(f"skill[{layer}] {md}: {e}")
                continue
            if stub.name not in index:
                index[stub.name] = stub  # 高层先占，低层同名被覆盖
    return index, errors


def load_body(stub: SkillStub) -> Skill:
    """stage2：读正文；目录型实例化专属工具（json schema + py 脚本）。"""
    resources = read_resources(stub, stub.source.read_bytes())
    text = resources[stub.source.name].decode("utf-8")
    _, body = parse_frontmatter(text.replace("\r\n", "\n").replace("\r", "\n"))
    content_hash, resource_hashes = resource_version(resources)
    tools = []
    for name in stub.dir_tools:
        tdir = stub.source.parent / "tools"
        schema = resources.get(f"tools/{name}.json")
        if schema is None:
            raise SkillParseError(f"专属工具 {name} 无法读取 schema")
        spec = json.loads(schema.decode("utf-8"))
        script = tdir / f"{name}.py"
        if not script.is_file():
            raise SkillParseError(f"专属工具 {name} 缺实现脚本 {script.name}")
        tools.append(ScriptTool(
            name=name,
            description=str(spec.get("description") or ""),
            schema=spec.get("parameters")
            or {"type": "object", "properties": {}},
            script=script,
        ))
    return Skill(
        stub=stub, body=body, script_tools=tuple(tools),
        content_hash=content_hash, resource_hashes=resource_hashes,
    )
