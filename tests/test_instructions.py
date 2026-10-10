"""指令文件加载测试：三层顺序、include 展开、深度/循环/越界/缺失。"""

from mewcode.memory.instructions import load_instructions


def w(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class TestLayers:
    def test_three_layers_order(self, tmp_path):
        cwd, home = tmp_path / "proj", tmp_path / "home"
        w(cwd / "MEWCODE.md", "根层")
        w(cwd / ".mewcode" / "MEWCODE.md", "项目配置层")
        w(home / ".mewcode" / "MEWCODE.md", "用户层")
        blocks = load_instructions(cwd, home)
        assert len(blocks) == 3
        assert "根层" in blocks[0].text
        assert "项目配置层" in blocks[1].text
        assert "用户层" in blocks[2].text
        assert all(not b.cache for b in blocks)

    def test_missing_layer_skipped(self, tmp_path):
        cwd, home = tmp_path / "proj", tmp_path / "home"
        w(cwd / "MEWCODE.md", "只有根层")
        blocks = load_instructions(cwd, home)
        assert len(blocks) == 1

    def test_no_files_empty(self, tmp_path):
        assert load_instructions(tmp_path / "a", tmp_path / "b") == []


class TestInclude:
    def test_inline_expand(self, tmp_path):
        cwd, home = tmp_path / "proj", tmp_path / "home"
        w(cwd / "MEWCODE.md", "前文\n@style.md\n后文")
        w(cwd / "style.md", "代码规范正文")
        blocks = load_instructions(cwd, home)
        assert "代码规范正文" in blocks[0].text
        assert "@style.md" not in blocks[0].text

    def test_nested_include(self, tmp_path):
        cwd, home = tmp_path / "proj", tmp_path / "home"
        w(cwd / "MEWCODE.md", "@a.md")
        w(cwd / "a.md", "A\n@b.md")
        w(cwd / "b.md", "B")
        text = load_instructions(cwd, home)[0].text
        assert "A" in text and "B" in text

    def test_depth_limit(self, tmp_path):
        cwd, home = tmp_path / "proj", tmp_path / "home"
        w(cwd / "MEWCODE.md", "@f1.md")
        for i in range(1, 7):  # f1→f2→…→f7 链
            nxt = f"@f{i + 1}.md" if i < 6 else "尾部"
            w(cwd / f"f{i}.md", f"L{i}\n{nxt}")
        text = load_instructions(cwd, home)[0].text
        assert "L5" in text
        assert "超深" in text

    def test_cycle_visited(self, tmp_path):
        cwd, home = tmp_path / "proj", tmp_path / "home"
        w(cwd / "MEWCODE.md", "@a.md")
        w(cwd / "a.md", "A\n@b.md")
        w(cwd / "b.md", "B\n@a.md")  # b→a 回环
        text = load_instructions(cwd, home)[0].text
        assert "A" in text and "B" in text and "循环" in text

    def test_escape_blocked(self, tmp_path):
        cwd, home = tmp_path / "proj", tmp_path / "home"
        outside = tmp_path / "secret.md"
        w(outside, "不该读到")
        w(cwd / "MEWCODE.md", "@../secret.md")
        text = load_instructions(cwd, home)[0].text
        assert "越界" in text and "不该读到" not in text

    def test_missing_annotated(self, tmp_path):
        cwd, home = tmp_path / "proj", tmp_path / "home"
        w(cwd / "MEWCODE.md", "@nothing.md")
        assert "不存在" in load_instructions(cwd, home)[0].text

    def test_user_layer_scope_is_home(self, tmp_path):
        """用户层 include 以 ~/.mewcode 为根域，能引用同目录文件。"""
        cwd, home = tmp_path / "proj", tmp_path / "home"
        w(home / ".mewcode" / "MEWCODE.md", "@prefs.md")
        w(home / ".mewcode" / "prefs.md", "用户偏好")
        blocks = load_instructions(cwd, home)
        assert "用户偏好" in blocks[0].text
