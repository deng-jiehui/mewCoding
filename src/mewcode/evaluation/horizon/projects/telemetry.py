"""存在乱序、重复、稀疏数据的传感器分窗管道。"""

from ..suite import Check, Project, Stage, source

FILES = {
    "app.py": source("""
    from ingest import normalize
    from windows import aggregate
    from export import serialize


    def execute(data):
        rows = normalize(data["events"])
        windows = aggregate(rows, data["width"])
        return serialize(windows)
"""),
    "ingest.py": source("""
    def normalize(events):
        return sorted(events, key=lambda e: e[0])
"""),
    "windows.py": source("""
    def aggregate(rows, width):
        totals = {}
        for when, device, value in rows:
            start = when // width * width
            key = start, device
            totals[key] = totals.get(key, 0) + value
        return totals
"""),
    "export.py": source("""
    def serialize(windows):
        return [[start, sensor, value] for (start, sensor), value in sorted(windows.items())]
"""),
}
REFERENCE = {
    "app.py": source("""
    from ingest import normalize
    from windows import aggregate, fill
    from export import serialize


    def execute(data):
        width = data["width"]
        origin = data.get("origin",0)
        rows = normalize(data["events"])
        windows = aggregate(rows,width,origin)
        if "range" in data:
            start,end = data["range"]
            windows = fill(windows,width,origin,start,end)
        return serialize(windows,data.get("detail",False))
"""),
    "ingest.py": source("""
    def normalize(events):
        selected = {}
        for i, row in enumerate(events):
            key=(row[1],row[3]) if len(row)==4 else (None,i)
            selected[key]=row[:3]
        return sorted(selected.values(),key=lambda r:r[0])
"""),
    "windows.py": source("""
    def aggregate(rows,width,origin):
        result={}
        for time,device,value in rows:
            start=origin+(time-origin)//width*width
            result.setdefault((start,device),[]).append(value)
        return result

    def fill(groups,width,origin,start,end):
        devices={device for _,device in groups}
        left=origin-((origin-start)//width)*width
        return {(t,d):groups.get((t,d),[]) for t in range(left,end,width) for d in devices}
"""),
    "export.py": source("""
    def serialize(groups,detail):
        rows=[]
        for (time,device),values in sorted(groups.items()):
            row=[time,device,sum(values)]
            if detail:
                row.extend([len(values),max(values,default=None)])
            rows.append(row)
        return rows
"""),
}


def row(name, events, expected, pub=False, **kw):
    return Check(name, {"events": events, "width": 10, **kw}, expected, pub)


A = [6, "a", 2, "x"]
B = [12, "b", 3, "x"]
C = [-4, "a", -1, "x"]
TASK = Project(
    "telemetry",
    "dev",
    "现有传感器统计服务接受 events 中的 [整数时刻,设备字符串,整数值] 和正整数窗口宽度 width，返回按窗口起点、设备名升序的 [起点,设备,和]。窗口左闭右开。",
    FILES,
    REFERENCE,
    (
        row(
            "旧版负数与排序",
            [[0, "z", 2], [-1, "b", -1], [2, "a", 5]],
            [[-10, "b", -1], [0, "a", 5], [0, "z", 2]],
            True,
        ),
        row("旧版空流", [], []),
    ),
    (
        Stage(
            "事件可选第四列字符串事件号。按(设备,事件号)只保留输入顺序中最后一条，即使时间更早也覆盖。没有事件号的行全部保留，不能互相覆盖。",
            (
                row("逆序纠正", [A, C], [[-10, "a", -1]], True),
                row("跨设备", [A, B, C], [[-10, "a", -1], [10, "b", 3]], True),
                row("不带事件号的重复", [[1, "a", 2], A, [1, "a", 2]], [[0, "a", 6]]),
                row(
                    "分窗前去重",
                    [A, [18, "a", 2, "x"], [18, "a", 3, "y"]],
                    [[10, "a", 5]],
                ),
                row(
                    "空字符串是有效编号",
                    [[4, "a", 2, ""], [1, "a", -3, ""]],
                    [[0, "a", -3]],
                ),
            ),
        ),
        Stage(
            "可选整数 origin 指定固定窗口锚点，起点为 origin 加宽度的整数倍，缺省 0。若 detail=true 每行再追加 [计数,最大值] 两列，以去重后数据计算。",
            (
                row("非零起点", [A, B], [[5, "a", 2], [5, "b", 3]], True, origin=5),
                row("展开", [A, [9, "a", -1]], [[0, "a", 1, 2, 2]], True, detail=True),
                row("下取整", [C], [[-7, "a", -1, 1, -1]], origin=3, detail=True),
                row(
                    "恰在起点",
                    [A, C, [-3, "a", 4]],
                    [[-4, "a", 3, 2, 4]],
                    origin=6,
                    detail=True,
                ),
                row("负锚点", [B], [[12, "b", 3]], origin=-8),
            ),
        ),
        Stage(
            "若传 range=[lo,hi]，只输出起点满足 lo<=起点<hi 的所有对齐窗口。为去重后出现过的每个设备补空窗，即使该设备的事件全部在范围外。空窗和为0，计数0，最大值 null。范围限制的是起点，不能剪掉窗内事件。",
            (
                row("补空窗", [A], [[0, "a", 2], [10, "a", 0]], True, range=[0, 20]),
                row(
                    "只看起点",
                    [B],
                    [[10, "b", 3, 1, 3]],
                    True,
                    range=[1, 11],
                    detail=True,
                ),
                row(
                    "早于所有值",
                    [A, B],
                    [[-10, "a", 0], [-10, "b", 0]],
                    range=[-14, -9],
                ),
                row(
                    "起点与补齐",
                    [A, C],
                    [[-5, "a", -1, 1, -1], [5, "a", 0, 0, None]],
                    range=[-5, 15],
                    origin=5,
                    detail=True,
                ),
                row("无对齐窗", [B], [], range=[1, 10]),
                row("无设备", [], [], range=[0, 21], detail=True),
            ),
        ),
    ),
)
