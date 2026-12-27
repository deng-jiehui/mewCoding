"""find_files / search_code 单测。"""

import pytest

from mewcode.tools.base import ToolContext
from mewcode.tools.search import FindFilesTool, SearchCodeTool


@pytest.fixture
def ctx(tmp_path):
    # 目录树：正常文件 + 排除目录干扰项
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("def foo():\n    pass\n", encoding="utf-8")
    (tmp_path / "src" / "b.txt").write_text("foo bar\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "c.py").write_text("secret\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "d.py").write_text("foo()\n", encoding="utf-8")
    return ToolContext(cwd=tmp_path)


async def test_find_glob(ctx, tmp_path):
    r = await FindFilesTool().run(ctx, pattern="*.py")
    assert r.content.startswith("无匹配文件")  # 顶层无 .py
    r2 = await FindFilesTool().run(ctx, pattern="**/*.py")
    assert "src" in r2.content and "a.py" in r2.content
    # .git / node_modules 排除
    assert "c.py" not in r2.content and "d.py" not in r2.content


async def test_find_no_match_and_bad_dir(ctx):
    r = await FindFilesTool().run(ctx, pattern="*.zzz")
    assert not r.is_error and "无匹配" in r.content
    r2 = await FindFilesTool().run(ctx, pattern="*.py", path="nonexist")
    assert r2.is_error


async def test_search_regex_output_format(ctx):
    r = await SearchCodeTool().run(ctx, pattern="def foo")
    assert not r.is_error
    assert "a.py:1: def foo():" in r.content
    # 排除目录命中不进结果
    r2 = await SearchCodeTool().run(ctx, pattern="foo")
    assert "d.py" not in r2.content  # node_modules 排除


async def test_search_include_filter(ctx):
    r = await SearchCodeTool().run(ctx, pattern="foo", include="*.txt")
    assert "b.txt:1: foo bar" in r.content
    assert "a.py" not in r.content


async def test_search_bad_regex(ctx):
    r = await SearchCodeTool().run(ctx, pattern="([bad")
    assert r.is_error and "正则" in r.content


async def test_search_one_file_keeps_include_size_and_binary_guards(ctx):
    tool = SearchCodeTool()
    result = await tool.run(ctx, pattern="foo", path="src/a.py")
    assert "a.py:1: def foo():" in result.content and "b.txt" not in result.content
    assert (
        "无匹配"
        in (
            await tool.run(ctx, pattern="foo", path="src/a.py", include="*.txt")
        ).content
    )
    for data in (b"foo\0binary", b"foo" + b" " * 1_048_576):
        (ctx.cwd / "src" / "x.dat").write_bytes(data)
        assert (
            "无匹配" in (await tool.run(ctx, pattern="foo", path="src/x.dat")).content
        )


async def test_search_file_refuses_excluded_and_outside_paths(ctx):
    for path in (".git/c.py", "node_modules/d.py", "../outside.py"):
        result = await SearchCodeTool().run(ctx, pattern=".", path=path)
        assert "secret" not in result.content and "foo()" not in result.content
        assert result.is_error or "无匹配" in result.content


async def test_search_broad_query_keeps_definition_and_file_diversity(ctx):
    # 字母靠前的同个大文件不能淹没项目定义或其他调用点。
    (ctx.cwd / "a.py").write_text("work(x)\n" * 140, encoding="utf-8")
    (ctx.cwd / "b.py").write_text("def helper(x=work):\n    pass\n")
    (ctx.cwd / "y.py").write_text("work(other)\n")
    (ctx.cwd / "z.py").write_text("async def work(x):\n    pass\n")
    reply = await SearchCodeTool().run(ctx, "work")
    lines = reply.content.splitlines()
    assert lines[0] == "z.py:1: async def work(x):"
    assert "y.py:1: work(other)" in lines[:5]
    assert "143" in lines[-1] and "offset=41" in lines[-1]
    assert len(lines) == 41


async def test_search_page_stable_and_scope_can_be_narrowed(ctx):
    from mewcode.tools import default_registry

    (ctx.cwd / "a.py").write_text("foo()\n" * 75)
    tool = SearchCodeTool()
    a = await tool.run(ctx, "foo", limit=12)
    b = await tool.run(ctx, "foo", offset=13, limit=15)
    whole = await tool.run(ctx, "foo", limit=100)
    rows = whole.content.splitlines()
    assert len(rows) == 77
    assert a.content.splitlines()[:-1] == rows[:12]
    assert b.content.splitlines()[:-1] == rows[12:27]
    scoped = await tool.run(ctx, "foo", include="src/*.py")
    assert "def foo" in scoped.content and len(scoped.content.splitlines()) == 1
    empty = await tool.run(ctx, "foo", offset=78)
    assert "77" in empty.content and "超出" in empty.content
    registry = default_registry()
    for params in ({"offset": 0}, {"limit": -1}, {"limit": 2001}):
        result = await registry.execute(
            ctx, "search_code", {"pattern": "foo", **params}
        )
        assert result.is_error


async def test_search_long_line_keeps_the_match_and_next_page(ctx):
    path = ctx.cwd / "bundle.js"
    path.write_text(
        ("天" * 12000 + "Needle()" + "海" * 2000 + "\n") * 20, encoding="utf-8"
    )
    reply = await SearchCodeTool().run(ctx, "Needle")
    assert "Needle()" in reply.content and "单行" in reply.content
    assert "offset=" in reply.content
    assert len(reply.content.encode()) < 9000


async def test_search_hit_cap_is_announced(ctx):
    path = ctx.cwd / "many.txt"
    path.write_text("x\n" * 2001)
    result = await SearchCodeTool().run(ctx, "^x$", offset=1999, path="many.txt")
    assert result.content.startswith("many.txt:1999:")
    assert "超过 2000" in result.content and "缩小" in result.content
    assert "offset=2001" not in result.content


async def test_search_cannot_follow_file_alias_to_excluded_folder(ctx):
    try:
        (ctx.cwd / "here.py").symlink_to(ctx.cwd / ".git" / "c.py")
    except OSError:
        pytest.skip("系统不允许创建符号链接")
    result = await SearchCodeTool().run(ctx, "secret")
    assert "here.py" not in result.content
    found = await FindFilesTool().run(ctx, "*.py")
    assert "here.py" not in found.content


async def test_missing_complex_regex_can_point_to_same_identifier(ctx):
    root = ctx.cwd / "src"
    (root / "api.py").write_text(
        "# heading\nclass UpdateRequest(object):  # original details\n    pass\n",
        encoding="utf-8",
    )
    pattern = r"\bUpdateRequest\s*\(key='opaque'\)"
    result = await SearchCodeTool().run(ctx, pattern)
    assert not result.is_error and result.content.startswith("无匹配")
    assert "同名声明" in result.content and "api.py:2" in result.content
    assert "original details" not in result.content
    assert "read_file" in result.content and "offset" in result.content

    (root / "caller.py").write_text("UpdateRequest(key='opaque')", encoding="utf-8")
    actual = await SearchCodeTool().run(ctx, pattern)
    assert "caller.py:1" in actual.content
    assert "api.py:2" not in actual.content and "同名声明" not in actual.content


async def test_regex_hints_obey_search_scope_and_cap(ctx):
    for name in [
        ".git/one.py",
        "node_modules/two.py",
        "src/three.txt",
        "src/bin.py",
        "src/huge.py",
        "four.py",
        "src/unrelated.py",
        "src/a1.py",
        "src/b1.py",
        "src/c1.py",
        "src/d1.py",
    ]:
        data = "def write_entry():\n    pass\n"
        if "bin.py" in name:
            data += "\0"
        elif "huge.py" in name:
            data += "x" * (1024 * 1024)
        elif "unrelated.py" in name:
            data = "def write_entry_impl(): pass\n"
        (ctx.cwd / name).write_bytes(data.encode())
    lookup = SearchCodeTool().run
    pattern = r"^write_entry\(value\)"
    scoped = await lookup(ctx, pattern, include="src/*.py")
    assert all(f"{name}1.py:1" in scoped.content for name in "abc")
    assert "d1.py" not in scoped.content and "bin.py" not in scoped.content
    assert "unrelated" not in scoped.content and "four.py" not in scoped.content
    for path in ("src/unrelated.py", "src/bin.py", "src/huge.py"):
        result = await lookup(ctx, pattern, path=path)
        assert "同名声明" not in result.content and "write_entry" in result.content
    hidden = await lookup(ctx, pattern, include="*o*.py")
    assert "one.py" not in hidden.content and "two.py" not in hidden.content


async def test_simple_regex_misses_unchanged(ctx):
    for query in ("unknown", ".*xyz", r"class\s+Request", r"def\s+get_item", "[a]bc"):
        result = await SearchCodeTool().run(ctx, query)
        assert result.content == f"无匹配（pattern={query!r}）"


async def test_phrase_hints_are_scoped_line_locations_only(ctx):
    sample = (
        "class ReadCacheEntry:\n"
        "    def read_cache_entry(self): pass  # private-content\n"
        "    # read-cache entry\n"
        "    # read-cache-entry\n"
    )
    for name in ("src/near.py", "src/unseen.txt", "outside.py", ".git/hidden.py"):
        (ctx.cwd / name).write_text(sample, encoding="utf-8")
    tool = SearchCodeTool()
    result = await tool.run(ctx, "read cache entry", path="src", include="*.py")
    assert result.content.startswith("无匹配") and "非正则命中" in result.content
    assert all(f"near.py:{i}" in result.content for i in range(1, 4))
    assert "ReadCacheEntry" in result.content and "read_cache_entry" in result.content
    for value in ("near.py:4", "private-content", "unseen", "outside", "hidden"):
        assert value not in result.content
    for pattern in ("read cache entr", "read cache entr[y]", r"read\s+cache entry"):
        miss = await tool.run(ctx, pattern, path="src")
        assert miss.content.startswith(f"无匹配（pattern={pattern!r}）")
        assert "near.py" not in miss.content and "近似写法" not in miss.content
    (ctx.cwd / "src/z.py").write_text("# read cache entry", encoding="utf-8")
    result = await tool.run(ctx, "read cache entry", path="src")
    assert "z.py:1" in result.content
    assert "near.py" not in result.content and "非正则命中" not in result.content


async def test_redundant_include_explains_search_root_without_relaxing_scope(ctx):
    result = await SearchCodeTool().run(ctx, "foo", path="src", include="src/a.py")
    assert result.content.startswith("无匹配")
    assert "include" in result.content and "相对" in result.content
    assert "a.py:1" not in result.content and "def foo" not in result.content


@pytest.mark.parametrize("pattern", [r"self\.store\.rows", r"\bself\._store\._rows\b"])
async def test_attribute_hint_limits_private_names_to_matching_dotted_chain(
    ctx, pattern
):
    sample = (
        "class Bucket:\n"
        "    def all_rows(self):\n"
        "        return self._store.rows  # internal_comment\n"
        "    def many(self):\n"
        "        return self.store._rows\n"
        "    def other(self):\n"
        "        return self.__store.rows, self._store.rows_total, yourself._store.rows\n"
    )
    for name in ("src/bucket.py", "src/bucket.txt", "elsewhere.py", ".git/hidden.py"):
        (ctx.cwd / name).write_text(sample, encoding="utf-8")
    tool = SearchCodeTool()
    result = await tool.run(ctx, pattern, path="src", include="*.py")
    assert result.content.startswith("无匹配") and "近似写法" in result.content
    assert "bucket.py:3 (self._store.rows)" in result.content
    assert "bucket.py:5 (self.store._rows)" in result.content
    for value in (
        "internal_comment",
        "bucket.txt",
        "elsewhere",
        "hidden",
        "bucket.py:7",
    ):
        assert value not in result.content
    assert not ctx.read_spans
    exact = "self.store.rows" if not pattern.startswith("\\b") else "self._store._rows"
    (ctx.cwd / "src/z.py").write_text(exact, encoding="utf-8")
    hit = await tool.run(ctx, pattern, path="src", include="*.py")
    assert "z.py:1" in hit.content and "近似写法" not in hit.content


@pytest.mark.parametrize(
    "pattern",
    [
        r"self\.store\.r[ow]+s",
        r"self\.store\.(rows|items)",
        r"self\.store\.__rows",
        r"self\.store\.row",
        r"self.store.rows",
        r"_self\.store\.rows",
        r"self\.STORE\.rows",
    ],
)
async def test_attribute_hint_never_interprets_general_regexes_or_mangles_names(
    ctx, pattern
):
    (ctx.cwd / "src/only.py").write_text("return self._store._rows", encoding="utf-8")
    result = await SearchCodeTool().run(ctx, pattern, path="src/only.py")
    assert "近似写法" not in result.content and "only.py" not in result.content


@pytest.mark.parametrize(
    "pattern", ["r'item|lookup'", r'R"def\s+fetch", ', " r'item' ,", 'r"item"']
)
async def test_wrapped_pattern_prompts_without_rewriting_the_query(ctx, pattern):
    (ctx.cwd / "src/query.py").write_text("def fetch(item): pass", encoding="utf-8")
    result = await SearchCodeTool().run(ctx, pattern, path="src")
    assert not result.is_error and result.content.startswith("无匹配")
    assert "外层" in result.content and "query.py" not in result.content
    assert not ctx.read_spans


@pytest.mark.parametrize(
    "pattern",
    ["r'item'", "r'item'|r'flag'", "prefixr'flag'", "r'flag", "'flag'", "r'flag' + x"],
)
async def test_exact_or_ambiguous_pattern_gets_no_wrapper_advice(ctx, pattern):
    (ctx.cwd / "src/query.py").write_text("pat = r'item'", encoding="utf-8")
    result = await SearchCodeTool().run(ctx, pattern, path="src")
    assert "外层" not in result.content
    if pattern == "r'item'":
        assert "query.py:1" in result.content
