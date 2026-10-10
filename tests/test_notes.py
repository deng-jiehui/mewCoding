"""自动笔记测试：触发判定、ops 应用、索引重建、上限、容错、全链路。"""

import pytest

from mewcode.memory.notes import NoteStore, _slugify
from mewcode.providers.base import Done, Message, Provider, TextDelta


class FakeProvider(Provider):
    def __init__(self, scripts):
        self.scripts = list(scripts)
        self.calls = 0

    async def stream(self, messages, *, system=None, tools=None):
        self.calls += 1
        for ev in self.scripts.pop(0) if self.scripts else [Done("x", None)]:
            if isinstance(ev, BaseException):
                raise ev
            yield ev


def store(tmp_path):
    return NoteStore(tmp_path / "proj", tmp_path / "home")


def udir(s):
    return s._dirs["user"]


def pdir(s):
    return s._dirs["project"]


class TestTrigger:
    def test_five_rounds(self, tmp_path):
        s = store(tmp_path)
        assert [s.should_update("普通输入") for _ in range(5)] == [
            False, False, False, False, True,
        ]
        assert s.should_update("普通输入") is False  # 清零重计

    def test_keyword_immediate(self, tmp_path):
        s = store(tmp_path)
        assert s.should_update("帮我记住：回复都用中文") is True
        assert s.should_update("remember this please") is True

    def test_slugify(self):
        assert _slugify("偏好中文回复!") == "偏好中文回复"
        assert _slugify("Use Tabs Not Spaces") == "use_tabs_not_spaces"
        assert _slugify("???") == "note"


class TestApply:
    def _op(self, **kw):
        base = {"op": "write", "scope": "user", "type": "user",
                "name": "偏好", "desc": "用中文", "body": "所有回复用中文"}
        base.update(kw)
        return base

    def test_write_creates_file(self, tmp_path):
        s = store(tmp_path)
        n = s._apply([self._op()])
        assert n == 1
        f = udir(s) / "user_偏好.md"
        text = f.read_text(encoding="utf-8")
        assert 'name: 偏好' in text and 'type: user' in text
        assert "所有回复用中文" in text

    def test_write_same_name_overwrites(self, tmp_path):
        s = store(tmp_path)
        s._apply([self._op(body="v1")])
        s._apply([self._op(body="v2")])
        files = list(udir(s).glob("user_偏好*.md"))
        assert len(files) == 1
        assert "v2" in files[0].read_text(encoding="utf-8")

    def test_slug_collision_suffix(self, tmp_path):
        s = store(tmp_path)
        s._apply([self._op(name="偏好")])
        # 不同 name 但 slug 相同 → -2 后缀（不覆盖）
        s._apply([self._op(name="偏好!!", body="另一个")])
        files = sorted(udir(s).glob("user_偏好*.md"))
        assert len(files) == 2

    def test_delete(self, tmp_path):
        s = store(tmp_path)
        s._apply([self._op()])
        n = s._apply([
            {"op": "delete", "scope": "user", "type": "user", "name": "偏好"}
        ])
        assert n == 1
        assert not list(udir(s).glob("user_*.md"))

    def test_invalid_scope_and_type_dropped(self, tmp_path):
        s = store(tmp_path)
        assert s._apply([self._op(scope="mars")]) == 0
        assert s._apply([self._op(type="mars")]) == 0

    def test_project_scope_dir(self, tmp_path):
        s = store(tmp_path)
        s._apply([self._op(scope="project", type="project")])
        assert list(pdir(s).glob("project_*.md"))


class TestIndex:
    def test_index_regen(self, tmp_path):
        s = store(tmp_path)
        s._apply([
            {"op": "write", "scope": "user", "type": "user",
             "name": "B", "desc": "d1", "body": "x"},
            {"op": "write", "scope": "user", "type": "project",
             "name": "A", "desc": "d2", "body": "y"},
        ])
        idx = s.index_text("user")
        assert "- [A](project_a.md) — d2" in idx
        assert "- [B](user_b.md) — d1" in idx
        assert idx.index("A") < idx.index("B")  # 按文件名排序

    def test_index_truncation(self, tmp_path):
        s = store(tmp_path)
        d = udir(s)
        d.mkdir(parents=True)
        for i in range(250):
            (d / f"user_n{i:03d}.md").write_text(
                f"---\nname: n{i}\ndescription: d\ntype: user\n---\nbody\n",
                encoding="utf-8",
            )
        idx = s.index_text("user")
        assert idx.startswith("[索引超上限截断]")
        assert idx.count("- [") <= 200

    def test_memory_md_written(self, tmp_path):
        s = store(tmp_path)
        s._apply([{"op": "write", "scope": "user", "type": "user",
                   "name": "X", "desc": "d", "body": "b"}])
        s.rebuild_index("user")
        md = (udir(s) / "MEMORY.md").read_text(encoding="utf-8")
        assert "- [X](user_x.md) — d" in md


@pytest.mark.asyncio
class TestUpdate:
    async def test_full_pipeline(self, tmp_path):
        s = store(tmp_path)
        provider = FakeProvider([[
            TextDelta(
                '[{"op":"write","scope":"user","type":"user",'
                '"name":"偏好中文","desc":"回复用中文","body":"用户要求中文"}]'
            ),
            Done("end_turn", None),
        ]])
        n = await s.update(provider, "记住用中文", "好的")
        assert n == 1
        assert list(udir(s).glob("user_偏好中文.md"))
        assert (udir(s) / "MEMORY.md").exists()

    async def test_bad_json_dropped(self, tmp_path):
        s = store(tmp_path)
        provider = FakeProvider([[TextDelta("不是JSON"), Done("x", None)]])
        assert await s.update(provider, "u", "a") == 0
        assert not udir(s).exists()

    async def test_empty_ops(self, tmp_path):
        s = store(tmp_path)
        provider = FakeProvider([[TextDelta("[]"), Done("x", None)]])
        assert await s.update(provider, "u", "a") == 0

    async def test_provider_error_swallowed(self, tmp_path):
        from mewcode.errors import ProviderError
        s = store(tmp_path)
        provider = FakeProvider([[ProviderError("挂")]])
        assert await s.update(provider, "u", "a") == 0
