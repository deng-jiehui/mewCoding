"""会议室利用率统计。覆盖区间并集、窗口边界、并发峰值。"""

from ..suite import Check, Project, Stage, source

FILES = {
    "app.py": source("""
    from records import load
    from rooms import partition
    from usage import minutes
    from report import render


    def execute(data):
        grouped = partition(load(data["records"]))
        return render({k: minutes(rows) for k, rows in grouped.items()})
    """),
    "records.py": source("""
    from filters import active
    from intervals import span


    def load(records):
        for record in records:
            if active(record):
                yield record["room"].strip().upper(), span(record)
    """),
    "filters.py": source("""
    def active(record):
        return not record.get("cancelled", False) and record["start"] < record["end"]
    """),
    "intervals.py": source("""
    def span(row):
        return row["start"], row["end"]
    """),
    "rooms.py": source("""
    def partition(records):
        grouped = {}
        for key, pair in records:
            grouped.setdefault(key, []).append(pair)
        return grouped
    """),
    "usage.py": source("""
    def minutes(rows):
        return sum(end - start for start, end in rows)
    """),
    "report.py": source("""
    def render(totals):
        return [{"room": key, "minutes": totals[key]} for key in sorted(totals)]
    """),
}

REFERENCE = {
    "app.py": source("""
    from records import load
    from rooms import partition
    from usage import minutes, measure
    from report import render


    def execute(data):
        grouped = partition(load(data["records"]))
        if data.get("mode") != "occupied":
            return render({k: minutes(rows) for k, rows in grouped.items()})
        result = []
        for name, rows in sorted(grouped.items()):
            duration, peak, first = measure(rows, data.get("window"))
            if duration:
                row = {"room": name, "minutes": duration}
                if data.get("stats"):
                    row.update(peak=peak, first=first)
                result.append(row)
        return result
    """),
    "usage.py": FILES["usage.py"]
    + source("""

    def measure(rows, window):
        changes = {}
        for start, end in rows:
            if window is not None:
                start = max(start, window[0])
                end = min(end, window[1])
            if start < end:
                changes[start] = changes.get(start, 0) + 1
                changes[end] = changes.get(end, 0) - 1
        previous = first = None
        active = covered = peak = 0
        for point, delta in sorted(changes.items()):
            if active:
                covered += point - previous
            active += delta
            if active > peak:
                first = point
                peak = active
            previous = point
        return covered, peak, first
    """),
}


def check(name, slots, expected, public=False, **options):
    records = []
    for code, start, end, *flags in slots:
        entry = {"room": code, "start": start, "end": end}
        if flags:
            entry["cancelled"] = flags[0]
        records.append(entry)
    rows = []
    for key, duration, *extra in expected:
        row = {"room": key, "minutes": duration}
        if extra:
            row.update(peak=extra[0], first=extra[1])
        rows.append(row)
    return Check(name, {"records": records, **options}, rows, public)


def occupied(*args, **kwargs):
    return check(*args, **kwargs, mode="occupied")


OVERLAP = [("a", 1, 6), (" A ", 4, 9)]
TASK = Project(
    "occupancy",
    "transfer",
    "会议室用量服务读取 records。room 为非空代号，去两端空白后转大写。"
    "start 与 end 为整数分钟，允许负数，区间左闭右开。忽略 cancelled=true、零长或反向区间。"
    "缺省模式把每条有效预约的分钟数相加，即使有重叠也重复计算。"
    "只返回有有效预约的房间，按代号升序，每行为包含 room 和 minutes 的对象。",
    FILES,
    REFERENCE,
    (
        check("旧版重叠", OVERLAP, [("A", 10)], True),
        check("旧版无效", [(" C", 2, 1), ("b", 0, 7, True), ("d", 0, 0)], []),
    ),
    (
        Stage(
            '增加 mode="occupied"，同一房间重叠分钟只计一次。输出字段、排序与过滤保持不变。',
            (
                occupied("并集", OVERLAP, [("A", 8)], True),
                occupied(
                    "分房",
                    [("b", 0, 2), ("A", 2, 4), ("B", 5, 7)],
                    [("A", 2), ("B", 4)],
                    True,
                ),
                occupied("嵌套", [("q", 3, 4), ("q", 0, 8), ("q", 2, 5)], [("Q", 8)]),
                occupied("重复预约", [("q", -2, 2)] * 3, [("Q", 4)]),
                occupied(
                    "取消项不能桥接",
                    [("a", 0, 2), ("a", 1, 7, True), ("a", 6, 8)],
                    [("A", 4)],
                ),
            ),
        ),
        Stage(
            "仅 occupied 模式支持可选 window=[lo,hi]。先把每条预约裁剪到这个左闭右开区间再统计。"
            "无交集的房间不输出，lo>=hi 返回空列表。缺省模式忽略 window。",
            (
                occupied("裁两侧", OVERLAP, [("A", 4)], True, window=[3, 7]),
                occupied(
                    "无交集",
                    [("a", 1, 2), ("B", 4, 8)],
                    [("B", 1)],
                    True,
                    window=[2, 5],
                ),
                occupied("反向窗", OVERLAP, [], window=[4, 2]),
                occupied(
                    "负数窗口",
                    [("c", -8, 0), ("b", -2, 3)],
                    [("B", 1), ("C", 4)],
                    window=[-5, -1],
                ),
                check("旧版忽略窗口", OVERLAP, [("A", 10)], window=[0, 2]),
            ),
        ),
        Stage(
            "仅在 occupied 模式且 stats=true 时，每行再加 peak 和 first。"
            "peak 是裁剪后同一时刻的最大同时预约数，重复预约分别计数。first 是最早到达该峰值的整数分钟。"
            "同一时刻结束与开始的预约不重叠。其他模式与未开启时不增加字段。",
            (
                occupied("峰值", OVERLAP, [("A", 8, 2, 4)], True, stats=True),
                occupied(
                    "峰值裁剪",
                    OVERLAP,
                    [("A", 2, 2, 5)],
                    True,
                    stats=True,
                    window=[5, 7],
                ),
                occupied(
                    "相邻区间与重复最高值",
                    [("x", 0, 2), ("x", 2, 4), ("x", 8, 9)],
                    [("X", 5, 1, 0)],
                    stats=True,
                ),
                occupied(
                    "同起点",
                    [("r", -1, 4)] * 3 + [("r", -2, 5, True)],
                    [("R", 5, 3, -1)],
                    stats=True,
                ),
                check(
                    "缺省模式不扩展", OVERLAP, [("A", 10)], stats=True, window=[2, 3]
                ),
            ),
        ),
    ),
)
