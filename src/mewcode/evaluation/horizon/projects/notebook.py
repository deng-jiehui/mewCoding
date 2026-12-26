"""文档站编译器。目录树、可重现的锚点、跨页引用诊断。"""

from ..suite import Check, Project, Stage, source

FILES = {
    "app.py": source("""
        from pages import load
        from indexer import headings
        from emit import render


        def execute(data):
            pages = load(data["pages"])
            index = {name: headings(text) for name, text in pages.items()}
            return render(index)
    """),
    "pages.py": source("""
        def load(items):
            return dict(sorted(items.items()))
    """),
    "lines.py": source("""
        def visible(text):
            yield from enumerate(text.splitlines(), 1)
    """),
    "indexer.py": source("""
        from lines import visible


        def headings(text):
            return [[1, line[2:].strip()] for _, line in visible(text)
                    if line.startswith("# ")]
    """),
    "anchors.py": source("""
        def anchor(title):
            return title.lower().replace(" ", "-")
    """),
    "links.py": source(r"""
        import re
        from lines import visible


        def find(text):
            for number, line in visible(text):
                for target in re.findall(r"\[[^\]]*\]\(([^)]+)\)", line):
                    yield number, target
    """),
    "emit.py": source("""
        def render(index):
            return {"toc": index}
    """),
}
REFERENCE = {
    "app.py": source("""
        from pages import load
        from indexer import headings
        from emit import render
        from anchors import assign
        from links import diagnose


        def execute(data):
            pages = load(data["pages"])
            index = {name: headings(text) for name, text in pages.items()}
            anchors = {name: assign(rows) for name, rows in index.items()}
            result = render(index)
            if data.get("anchors"):
                result["anchors"] = anchors
            if data.get("lint"):
                result["broken"] = diagnose(pages, anchors)
            return result
    """),
    "lines.py": source("""
        def visible(text):
            inside = False
            for number, line in enumerate(text.splitlines(), 1):
                if line.startswith("```"):
                    inside = not inside
                elif not inside:
                    yield number, line
    """),
    "indexer.py": source("""
        import re
        from lines import visible


        def headings(text):
            result = []
            for _, line in visible(text):
                match = re.fullmatch(r"(#{1,6}) (.*)", line)
                if match and match[2].strip():
                    result.append([len(match[1]), match[2].strip()])
            return result
    """),
    "anchors.py": source("""
        def anchor(title):
            normalized = "".join(c if c.isalnum() else " " for c in title.lower())
            return "-".join(normalized.split()) or "section"


        def assign(rows):
            seen = set()
            result = []
            for _, title in rows:
                key = base = anchor(title)
                number = 1
                while key in seen:
                    number += 1
                    key = f"{base}-{number}"
                seen.add(key)
                result.append(key)
            return result
    """),
    "links.py": source(r"""
        import posixpath
        import re
        from lines import visible


        def find(text):
            for number, line in visible(text):
                for target in re.findall(r"\[[^\]]*\]\(([^)]+)\)", line):
                    yield number, target


        def diagnose(pages, anchors):
            broken = []
            for name, text in sorted(pages.items()):
                for number, target in find(text):
                    if target.startswith(("https://", "http://", "mailto:")):
                        continue
                    path, _, fragment = target.partition("#")
                    dest = posixpath.normpath(posixpath.join(posixpath.dirname(name),path)) if path else name
                    if dest not in pages:
                        broken.append([name, number, target, "page"])
                    elif fragment and fragment not in anchors[dest]:
                        broken.append([name, number, target, "anchor"])
            return broken
    """),
}


def row(name, body, toc, public=False, *, ids=None, issues=None):
    data = {"pages": body if isinstance(body, dict) else {"p.md": body}}
    result = {"toc": toc if isinstance(toc, dict) else {"p.md": toc}}
    if ids is not None:
        data["anchors"] = True
        result["anchors"] = ids if isinstance(ids, dict) else {"p.md": ids}
    if issues is not None:
        data["lint"] = True
        result["broken"] = issues
    return Check(name, data, result, public)


PAGES = {
    "docs/index.md": "# Home\n[a](../ref.md#x-2) [b](./other.md#x)\n[c](#Home)\n[d](#home)",
    "ref.md": "# X\n## X\n[e](docs/./index.md#home)\n[f](#missing)",
}
TOC = {"docs/index.md": [[1, "Home"]], "ref.md": [[1, "X"], [2, "X"]]}
IDS = {"docs/index.md": ["home"], "ref.md": ["x", "x-2"]}
ISSUES = [
    ["docs/index.md", 2, "./other.md#x", "page"],
    ["docs/index.md", 3, "#Home", "anchor"],
    ["ref.md", 4, "#missing", "anchor"],
]
TASK = Project(
    "notebook",
    "holdout",
    '文档站编译器。输入 pages 为文档相对路径到文本的映射。原返回 {"toc":{路径:[[标题级别,标题文字],...]}}，每页按出现顺序收录标题，空页也保留。仅按指定简化规则处理。',
    FILES,
    REFERENCE,
    (
        row("旧标题", "# Welcome\nBody\n# Notes", [[1, "Welcome"], [1, "Notes"]], True),
        row("空站", {}, {}),
    ),
    (
        Stage(
            "每行从列一开始，1 到 6 个 # 紧跟一个 ASCII 空格才是标题。取余下内容首尾 strip 后非空的文字，末尾 # 保留。忽略围栏内及围栏行，列一以三个反引号起始的每行切换进出，未闭合则忽略到页尾，每页状态独立。",
            (
                row("多级", "# A\n## B\n#### D", [[1, "A"], [2, "B"], [4, "D"]], True),
                row("代码区", "```py\n# nope\n```\n### yes", [[3, "yes"]], True),
                row(
                    "空白与边界",
                    " # skip\n##X\n###\tx\n####### no\n#  \n######   Six #  ",
                    [[6, "Six #"]],
                ),
                row("多围栏", "```\na\n```\n# Ok\n```py\n# Ignore", [[1, "Ok"]]),
                row("换行符", "## A\r\n# B\r\n", [[2, "A"], [1, "B"]]),
                row(
                    "按页重置",
                    {"a": "```\n# no", "b": "# ok"},
                    {"a": [], "b": [[1, "ok"]]},
                ),
            ),
        ),
        Stage(
            "仅当 anchors=true 时增加 anchors 字典，每页一个与目录等长的锚点字符串列表。标题先 lower()，每段连续的非字母数字（以 Python isalnum 判定）变为一个短横线，去首尾短横线，空则 section。每页独立按出现次序去重，原值已用则依次尝试在原值后加 -2、-3 等，取首个未用名。",
            (
                row(
                    "多语言",
                    "# A + B!\n## 中文_12",
                    [[1, "A + B!"], [2, "中文_12"]],
                    True,
                    ids=["a-b", "中文-12"],
                ),
                row(
                    "冲突",
                    "# A\n## A\n# A",
                    [[1, "A"], [2, "A"], [1, "A"]],
                    True,
                    ids=["a", "a-2", "a-3"],
                ),
                row(
                    "后缀冲突",
                    "# Q\n# q-2\n# Q\n# q-2",
                    [[1, "Q"], [1, "q-2"], [1, "Q"], [1, "q-2"]],
                    ids=["q", "q-2", "q-3", "q-2-2"],
                ),
                row(
                    "空键",
                    "# !!!\n# Section",
                    [[1, "!!!"], [1, "Section"]],
                    ids=["section", "section-2"],
                ),
                row(
                    "每页独立",
                    {"a": "# A", "b": "# A", "c": ""},
                    {"a": [[1, "A"]], "b": [[1, "A"]], "c": []},
                    ids={"a": ["a"], "b": ["a"], "c": []},
                ),
                row("围栏不占名", "```\n# Hi\n```\n## Hi", [[2, "Hi"]], ids=["hi"]),
            ),
        ),
        Stage(
            '仅当 lint=true 时增加 broken 数组。按源路径字典序、行号、行内出现顺序，使用 links.find 的简单语法扫描围栏外链接，行号从 1 开始。忽略 http://、https://、mailto:。目标按首个 # 切为路径及片段，空路径指本页，否则相对源页目录按 POSIX 规范化。缺页记 [源路径,行号,原目标,"page"]，页存在但非空片段不精确匹配任一该页锚点时记 "anchor"。即使未开启 anchors 也要独立诊断。',
            (
                row(
                    "同页",
                    "# Hi\n[x](#hi) [x](#bad)",
                    [[1, "Hi"]],
                    True,
                    issues=[["p.md", 2, "#bad", "anchor"]],
                ),
                row(
                    "缺页面",
                    "[a](a#x)\n[b](https://site/a)",
                    [],
                    True,
                    issues=[["p.md", 1, "a#x", "page"]],
                ),
                row("跨页", PAGES, TOC, issues=ISSUES),
                row("两个开关同时打开", PAGES, TOC, ids=IDS, issues=ISSUES),
                row(
                    "围栏与行号",
                    "```\n[x](no)\n```\n[x](a)[y](b)",
                    [],
                    issues=[["p.md", 4, "a", "page"], ["p.md", 4, "b", "page"]],
                ),
                row("邮件及空锚", "[a](mailto:t) [b](#) [c](p.md#)", [], issues=[]),
                row(
                    "按源页排序",
                    {"z": "[a](y)", "a": "[b](../m)"},
                    {"z": [], "a": []},
                    issues=[["a", 1, "../m", "page"], ["z", 1, "y", "page"]],
                ),
            ),
        ),
    ),
)
