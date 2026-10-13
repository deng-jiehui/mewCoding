"""Phase 12 T1：角色模型 + align_seed 上提。"""

from __future__ import annotations

from pathlib import Path

from mewcode.conversation import align_seed
from mewcode.providers.base import Message, ToolResultBlock, ToolUseBlock
from mewcode.subagent.model import parse_role, scan


def _write(root: Path, name: str, meta: str, body: str = "正文") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    p = root / name
    p.write_text(f"---\n{meta}---\n{body}\n", encoding="utf-8")
    return p


def _msg(role, content):
    return Message(role, content)


class TestParse:
    def test_valid(self, tmp_path):
        p = _write(tmp_path, "a.md", (
            "name: A\n"
            "description: 角色A\n"
            "tools: [read_file]\n"
            "disallowedTools: [run_command]\n"
            "model: sonnet\n"
            "permissionMode: strict\n"
            "maxTurns: 10\n"
        ), body="系统提示体")
        role, warns = parse_role(p, "project")
        assert role is not None and warns == []
        assert role.name == "a" and role.desc == "角色A"
        assert role.tools == ("read_file",)
        assert role.disallowed == ("run_command",)
        assert role.model == "sonnet"
        assert role.permission_mode == "strict"
        assert role.max_turns == 10
        assert role.system_prompt == "系统提示体"

    def test_defaults(self, tmp_path):
        p = _write(tmp_path, "b.md", "name: b\ndescription: d\n")
        role, _ = parse_role(p, "user")
        assert role.model == "inherit"
        assert role.permission_mode == "default"
        assert role.max_turns == 0
        assert role.tools == () and role.disallowed == ()

    def test_system_prompt_field_overrides_body(self, tmp_path):
        p = _write(tmp_path, "c.md", (
            "name: c\ndescription: d\n"
            'systemPrompt: "字段提示"\n'
        ), body="正文提示")
        role, _ = parse_role(p, "user")
        assert role.system_prompt == "字段提示"

    def test_dontask_maps_permissive(self, tmp_path):
        p = _write(tmp_path, "d.md", (
            "name: d\ndescription: d\npermissionMode: dontAsk\n"
        ))
        role, warns = parse_role(p, "user")
        assert role.permission_mode == "permissive" and warns == []

    def test_missing_name_skipped(self, tmp_path):
        p = _write(tmp_path, "e.md", "description: d\n")
        role, warns = parse_role(p, "user")
        assert role is None and any("name" in w for w in warns)

    def test_missing_desc_skipped(self, tmp_path):
        p = _write(tmp_path, "f.md", "name: f\n")
        role, warns = parse_role(p, "user")
        assert role is None and any("description" in w for w in warns)

    def test_no_frontmatter_skipped(self, tmp_path):
        tmp_path.mkdir(parents=True, exist_ok=True)
        p = tmp_path / "g.md"
        p.write_text("没有围栏", encoding="utf-8")
        role, warns = parse_role(p, "user")
        assert role is None and warns

    # AC22：非法字段 warning + fallback，文件仍加载
    def test_bad_model_fallback(self, tmp_path):
        p = _write(tmp_path, "h.md", (
            'name: h\ndescription: d\nmodel: "??? bad !!!"\n'
        ))
        role, warns = parse_role(p, "user")
        assert role is not None and role.model == "inherit"
        assert any("model" in w for w in warns)

    def test_literal_model_ok(self, tmp_path):
        p = _write(tmp_path, "i.md", (
            "name: i\ndescription: d\nmodel: gpt-4o-mini\n"
        ))
        role, warns = parse_role(p, "user")
        assert role.model == "gpt-4o-mini" and warns == []

    def test_bad_mode_fallback(self, tmp_path):
        p = _write(tmp_path, "j.md", (
            "name: j\ndescription: d\npermissionMode: banana\n"
        ))
        role, warns = parse_role(p, "user")
        assert role is not None and role.permission_mode == "default"
        assert any("permissionMode" in w for w in warns)


class TestScan:
    def test_layer_override(self, tmp_path):
        """四层覆盖：project > user > builtin > plugin。"""
        for layer in ("plugin", "builtin", "user", "project"):
            root = tmp_path / layer
            _write(root, "x.md", (
                "name: x\n"
                f"description: {layer}版\n"
            ))
        roots = [
            ("project", tmp_path / "project"),
            ("user", tmp_path / "user"),
            ("builtin", tmp_path / "builtin"),
            ("plugin", tmp_path / "plugin"),
        ]
        index, warns = scan(roots)
        assert warns == []
        assert index["x"].desc == "project版"
        assert index["x"].layer == "project"

    def test_bad_file_skipped_others_ok(self, tmp_path):
        _write(tmp_path, "ok.md", "name: ok\ndescription: d\n")
        _write(tmp_path, "bad.md", "description: 无名字\n")
        index, warns = scan([("project", tmp_path)])
        assert set(index) == {"ok"} and warns

    def test_missing_dir_ok(self, tmp_path):
        index, warns = scan([("project", tmp_path / "nope")])
        assert index == {} and warns == []


class TestAlignSeed:
    def test_plain_tail(self):
        msgs = [
            _msg("user", "a"), _msg("assistant", "b"),
            _msg("user", "c"), _msg("assistant", "d"), _msg("user", "e"),
        ]
        assert align_seed(msgs, 3) == msgs[-3:]  # 首条已是普通 user 不扩

    def test_extends_past_assistant_head(self):
        msgs = [
            _msg("user", "u1"), _msg("assistant", "a1"), _msg("user", "u2"),
        ]
        seed = align_seed(msgs, 2)
        assert seed == msgs  # 首条是 assistant → 向前扩到 user

    def test_extends_past_tool_result_head(self):
        tu = ToolUseBlock("i", "t", {})
        tr = ToolResultBlock("i", "r", False)
        msgs = [
            _msg("user", "u1"),
            _msg("assistant", [tu]),
            _msg("user", [tr]),
            _msg("assistant", "a2"),
            _msg("user", "u2"),
        ]
        seed = align_seed(msgs, 3)
        assert seed == msgs  # 首条是 tool_result user → 扩到 u1

    def test_empty_and_zero(self):
        assert align_seed([], 3) == []
        assert align_seed([_msg("user", "a")], 0) == []
