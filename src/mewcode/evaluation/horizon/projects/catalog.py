"""多租户目录同步。跨模块的版本决议、补丁回放、分页和增量拉取。"""

from ..suite import Check, Project, Stage, source

FILES = {
    "app.py": source("""
    from merge import collect
    from query import visible
    from output import render


    def execute(data):
        index = collect(data["events"])
        return render(visible(index, data["tenant"]))
"""),
    "schema.py": source("""
    from dataclasses import dataclass


    @dataclass(frozen=True)
    class Record:
        tenant: str
        key: str
        version: int
        fields: dict


    def parse(item):
        return Record(*item)
"""),
    "merge.py": source("""
    from schema import parse


    def collect(events):
        index = {}
        for raw in events:
            row = parse(raw)
            index[row.tenant, row.key] = row
        return index
"""),
    "query.py": source("""
    def visible(index, tenant):
        rows = [r for r in index.values() if r.tenant == tenant]
        return sorted(rows, key=lambda r: r.key)
"""),
    "output.py": source("""
    def render(rows):
        return [[row.key, row.fields] for row in rows]
"""),
}
REFERENCE = {
    "app.py": source("""
    from merge import collect
    from query import visible
    from output import render


    def execute(data):
        index = collect(data["events"], data.get("patch", False))
        page = data.get("page")
        rows = visible(index, data["tenant"], page)
        return render(rows, page)
"""),
    "merge.py": source("""
    from schema import Record, parse


    def collect(events, patch=False):
        revisions = {}
        for raw in events:
            row = parse(raw)
            revisions[row.tenant, row.key, row.version] = row
        index = {}
        for row in sorted(revisions.values(), key=lambda r: r.version):
            key = (row.tenant, row.key)
            fields = row.fields
            if patch and fields is not None:
                base = index[key].fields if key in index else None
                fields = dict(base or {})
                for name, value in row.fields.items():
                    if value is None:
                        fields.pop(name, None)
                    else:
                        fields[name] = value
            index[key] = Record(*key, row.version, fields)
        return index
"""),
    "query.py": source("""
    def visible(index, tenant, page):
        rows = [r for r in index.values() if r.tenant == tenant]
        if page is None:
            return sorted((r for r in rows if r.fields is not None), key=lambda r: r.key)
        after = page.get("after")
        rows.sort(key=lambda r: (r.version, r.key))
        return [r for r in rows if after is None or [r.version, r.key] > after]
"""),
    "output.py": source("""
    def render(rows, page):
        if page is None:
            return [[row.key, row.fields] for row in rows]
        limit = page["limit"]
        items = [[r.key, r.version, r.fields] for r in rows[:limit]]
        last = rows[limit-1] if len(rows) > limit else None
        return {"items": items, "next": [last.version, last.key] if last else None}
"""),
}


def event(key, v, fields, tenant="t"):
    return [tenant, key, v, fields]


def row(name, events, expected, public=False, **options):
    return Check(name, {"tenant": "t", "events": events, **options}, expected, public)


def page(
    name, events, items, public=False, *, limit=2, after=None, more=None, **options
):
    query = {"limit": limit}
    if after is not None:
        query["after"] = after
    return row(
        name, events, {"items": items, "next": more}, public, page=query, **options
    )


A = event("a", 1, {"x": 1, "tag": "ok"})
B = event("b", 2, {"x": 2})
C = event("a", 3, {"x": 3})
D = event("b", 3, None)
X = event("a", 5, {"private": 1}, "x")
E = event("a", 4, {})
F = event("c", 3, {"ok": False})
LOG = [F, A, X, B, D, C]
TASK = Project(
    "catalog",
    "holdout",
    "多租户商品目录。输入 tenant 和 events。事件为 [租户字符串,键字符串,非负整数版本,字段对象]。默认返回目标租户按键升序的 [键,字段对象] 列表。所有字符串排序均用 Python 默认顺序。",
    FILES,
    REFERENCE,
    (
        row("旧列表", [B, A, X], [["a", A[3]], ["b", B[3]]], True),
        row("隔离租户", [X], []),
    ),
    (
        Stage(
            "支持乱序、重复和删除。每个租户每个键只保留最高版本事件，版本相同取输入靠后的事件。字段对象整体替换，字段对象本身为 null 表示删除，删除后更高版本可恢复。不能误删空对象。",
            (
                row("旧版本后到", [C, A], [["a", C[3]]], True),
                row("已删除", [D, B, X], [], True),
                row("同版本删除", [B, event("b", 2, None)], []),
                row("相同版本恢复", [D, event("b", 3, {})], [["b", {}]]),
                row("后续恢复", [E, C, event("a", 2, None), A], [["a", {}]]),
                row(
                    "隔离删除", [X, event("a", 99, None), A], [["a", X[3]]], tenant="x"
                ),
                row("空值保留", [A, event("a", 2, {"x": None})], [["a", {"x": None}]]),
            ),
        ),
        Stage(
            "新增可选 patch=true，先按租户、键、版本去重（同版本仅最后事件生效），再按版本从小到大回放。对象仅覆盖列出的顶层字段，字段值 null 表示移除对应字段，嵌套对象整体覆盖。整条删除清空历史，之后的新对象从空开始。patch 缺省或为 false 保持旧行为。",
            (
                row(
                    "按序合并", [C, A], [["a", {"x": 3, "tag": "ok"}]], True, patch=True
                ),
                row(
                    "移除列",
                    [A, event("a", 2, {"x": None})],
                    [["a", {"tag": "ok"}]],
                    True,
                    patch=True,
                ),
                row(
                    "同版先去重",
                    [C, event("a", 3, {"z": 4}), A],
                    [["a", dict(A[3], z=4)]],
                    patch=True,
                ),
                row(
                    "撤回同版删除",
                    [A, event("a", 3, None), C],
                    [["a", dict(A[3], x=3)]],
                    patch=True,
                ),
                row("全量替换", [A, E], [["a", {}]], patch=False),
                row("空白补丁", [X, E, A], [["a", A[3]]], patch=True),
                row(
                    "重新开始",
                    [A, E, event("a", 2, None), C],
                    [["a", C[3]]],
                    patch=True,
                ),
                row(
                    "零和嵌套",
                    [
                        event("u", 1, {"i": {"a": 1}}),
                        event("u", 2, {"i": {"b": None}, "x": 0}),
                    ],
                    [["u", {"i": {"b": None}, "x": 0}]],
                    patch=True,
                ),
            ),
        ),
        Stage(
            '新增可选 page 对象，包含正整数 limit 和可选 after=[版本,键]。先计算目标租户每个键的最终状态，含删除标记。按 (最终版本,键) 升序，仅取严格晚于 after 的前 limit 个键。此模式返回 {"items":[[键,最终版本,字段对象或删除标记null],...],"next":游标}。只有仍有下一页时 next 才是本页末项的 [版本,键]，否则 next 为 null。',
            (
                page(
                    "首页", LOG, [["a", 3, C[3]], ["b", 3, None]], True, more=[3, "b"]
                ),
                page("尾页", LOG, [["c", 3, F[3]]], True, after=[3, "b"]),
                page("恰好整页", LOG, [["b", 3, None], ["c", 3, F[3]]], after=[3, "a"]),
                page(
                    "不存在的游标",
                    LOG,
                    [["b", 3, None]],
                    after=[3, "aa"],
                    limit=1,
                    more=[3, "b"],
                ),
                page("超过末尾", LOG, [], after=[4, ""]),
                page(
                    "合并不丢历史",
                    LOG,
                    [["a", 3, dict(A[3], x=3)]],
                    after=[2, "z"],
                    limit=1,
                    more=[3, "a"],
                    patch=True,
                ),
                page("同名无关", LOG, [["a", 5, X[3]]], limit=1, tenant="x"),
                page(
                    "零版本先出", [B, event("z", 0, {})], [["z", 0, {}], ["b", 2, B[3]]]
                ),
            ),
        ),
    ),
)
