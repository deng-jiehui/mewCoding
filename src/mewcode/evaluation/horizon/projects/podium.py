"""比赛名次服务。保留输入顺序、并列边界与撤销后的原始序号。"""

from ..suite import Check, Project, Stage, source

FILES = {
    "app.py": source("""
    from records import parse
    from ordering import arrange
    from export import render


    def execute(data):
        rows = parse(data["scores"])
        return render(arrange(rows))
    """),
    "records.py": source("""
    def parse(scores):
        return [(name, points) for name, points in scores]
    """),
    "ordering.py": source("""
    def arrange(rows):
        return sorted(rows, key=lambda item: -item[1])
    """),
    "export.py": source("""
    def render(rows):
        return [[name, value] for name, value in rows]
    """),
}

REFERENCE = {
    "app.py": source("""
    from records import parse
    from ordering import arrange, cut
    from export import render


    def execute(data):
        rows = parse(data["scores"], data.get("void", []))
        if data.get("group"):
            scores = {}
            for name, value in rows:
                scores[name] = scores.get(name, 0) + value
            rows = scores.items()
        return render(cut(arrange(rows), data.get("top")))
    """),
    "records.py": source("""
    def parse(scores, void=()):
        banned = {index for index in void if index >= 0}
        return [tuple(row) for index, row in enumerate(scores) if index not in banned]
    """),
    "ordering.py": FILES["ordering.py"]
    + source("""

    def cut(rows, top):
        if top is None or top >= len(rows):
            return rows
        if top <= 0:
            return []
        lowest = rows[top - 1][1]
        return [pair for pair in rows if pair[1] >= lowest]
    """),
}


def check(label, rows, expected, public=False, **options):
    return Check(
        label,
        {"scores": [list(row) for row in rows], **options},
        [list(row) for row in expected],
        public,
    )


BASE = [("Z", 3), ("A", 4), ("Z", 1), ("B", 2)]
TASK = Project(
    "podium",
    "transfer",
    "比赛成绩服务的 scores 是由 [名字,分数] 组成的列表。名字为非空字符串，区分大小写，"
    "分数为整数，可以是负数。返回按分数降序的同格式列表。同分按输入顺序，默认同名多条分别保留。",
    FILES,
    REFERENCE,
    (
        check("原始顺序", BASE, [("A", 4), ("Z", 3), ("B", 2), ("Z", 1)], True),
        check(
            "旧版并列", [("a", 0), ("A", 0), ("a", 0)], [("a", 0), ("A", 0), ("a", 0)]
        ),
    ),
    (
        Stage(
            "增加可选布尔参数 group。为真时，同名得分先求和再排序，同分按这个名字第一次出现的先后。",
            (
                check(
                    "同名累计", BASE, [("Z", 4), ("A", 4), ("B", 2)], True, group=True
                ),
                check(
                    "扣分落后",
                    [("m", 7), ("n", 5), ("m", -4)],
                    [("n", 5), ("m", 3)],
                    True,
                    group=True,
                ),
                check(
                    "全抵消",
                    [("r", -3), ("r", 3), ("z", -2)],
                    [("r", 0), ("z", -2)],
                    group=True,
                ),
                check(
                    "保持大小写",
                    [("r", 2), ("R", 1), ("R", 1)],
                    [("r", 2), ("R", 2)],
                    group=True,
                ),
                check("空表", [], [], group=True),
            ),
        ),
        Stage(
            "新增可选整数 top，两种模式都在排序后截取前 top 行，并保留所有与最后一行同分的后续行。"
            "top 不大于零返回空列表，未提供时不截断。",
            (
                check("累计并列", BASE, [("Z", 4), ("A", 4)], True, group=True, top=1),
                check("个人截取", BASE, [("A", 4), ("Z", 3)], True, top=2),
                check("非正", BASE, [], top=-1),
                check(
                    "最后并列",
                    [("u", 1), ("v", 2), ("u", 1), ("z", 0)],
                    [("v", 2), ("u", 1), ("u", 1)],
                    top=2,
                ),
                check(
                    "超出长度", BASE, [("Z", 4), ("A", 4), ("B", 2)], group=True, top=6
                ),
            ),
        ),
        Stage(
            "新增可选整数列表 void。先删掉对应的原始输入行，序号从零开始，重复或越界序号忽略。"
            "接着再做可选合并、排序和截取。并列时只考虑仍保留的行的先后。",
            (
                check(
                    "撤销再合并",
                    BASE,
                    [("A", 4), ("Z", 3), ("B", 2)],
                    True,
                    void=[2],
                    group=True,
                ),
                check("按原序号删除", BASE, [("Z", 3), ("Z", 1)], True, void=[1, 3]),
                check(
                    "首次出现变化",
                    [("q", 0), ("z", 2), ("q", 2)],
                    [("z", 2), ("q", 2)],
                    void=[0],
                    top=1,
                    group=True,
                ),
                check(
                    "重复和越界",
                    BASE,
                    [("A", 4)],
                    void=[0, 0, -1, 88],
                    top=1,
                    group=True,
                ),
                check("清空", BASE, [], void=[3, 0, 1, 2], top=2),
            ),
        ),
    ),
)
