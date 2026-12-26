"""代码编辑器。精确替换、原子变更集、撤销和重做。"""

from ..suite import Check, Project, Stage, source

FILES = {
    "app.py": source("""
    from workspace import Workspace
    from commands import dispatch
    from output import render


    def execute(data):
        work = Workspace(data["files"])
        statuses = []
        for item in data["ops"]:
            statuses.append(dispatch(work, item))
        return render(work, statuses)
"""),
    "workspace.py": source("""
    class Workspace:
        def __init__(self, files):
            self.files = dict(files)

        def read(self, path):
            return self.files.get(path)

        def write(self, path, text):
            self.files[path] = text
"""),
    "commands.py": source("""
    from edits import replace


    def dispatch(work, item):
        if item[0] == "edit":
            return replace(work, *item[1:])
        return "unsupported"
"""),
    "edits.py": source("""
    def replace(work, path, old, new):
        text = work.read(path)
        if text is None:
            return "missing"
        if not old or old not in text:
            return "not_found"
        work.write(path, text.replace(old, new, 1))
        return "ok"
"""),
    "output.py": source("""
    def render(work, statuses):
        return {"files": work.files, "statuses": statuses}
"""),
}
REFERENCE = {
    "workspace.py": source("""
    class Workspace:
        def __init__(self, files):
            self.files = dict(files)
            self.history = []
            self.future = []

        def read(self, path):
            return self.files.get(path)

        def write(self, path, text):
            self.files[path] = text

        def travel(self, undo):
            src, dst = (self.history, self.future) if undo else (self.future, self.history)
            if not src:
                return "empty"
            dst.append(self.files)
            self.files = src.pop()
            return "ok"
"""),
    "commands.py": source("""
    from edits import replace


    def change(work, item):
        if item[0] == "edit":
            return replace(work, *item[1:])
        if item[0] == "move":
            src, dst = item[1:]
            if src not in work.files:
                return "missing"
            if dst in work.files:
                return "exists"
            work.write(dst, work.files.pop(src))
            return "ok"
        return "unsupported"


    def dispatch(work, item):
        if item[0] in ("undo", "redo"):
            return work.travel(item[0] == "undo")
        before = work.files.copy()
        batch = item[0] == "batch"
        for i, part in enumerate(item[1] if batch else [item]):
            status = change(work, part)
            if status != "ok":
                work.files = before
                return [i, status] if batch else status
        if before != work.files:
            work.history.append(before)
            work.future.clear()
        return "ok"
"""),
    "edits.py": source("""
    def replace(work, path, old, new, mode=None):
        text = work.read(path)
        if text is None:
            return "missing"
        if not old or old not in text:
            return "not_found"
        total = text.count(old)
        if mode == "all":
            result = text.replace(old,new)
        elif mode is None and total > 1:
            return "ambiguous"
        else:
            index = 1 if mode is None else mode
            if not 1 <= index <= total:
                return "not_found"
            left, right = text.split(old,index)[:-1], text.split(old,index)[-1]
            result = old.join(left) + new + right
        work.write(path, result)
        return "ok"
"""),
}


def edit(old="a", new="z", *opts, file="x"):
    return ["edit", file, old, new, *opts]


def row(name, ops, statuses, expected, public=False, *, files=None):
    return Check(
        name,
        {"files": files if files is not None else {"x": "aba"}, "ops": ops},
        {"files": expected, "statuses": statuses},
        public,
    )


ONE = edit("b", "c")
ALL = edit("a", "b", "all")
MOVE = ["move", "x", "y"]
UNDO = ["undo"]
REDO = ["redo"]
TX = ["batch", [ALL, MOVE, edit("b", "q", 2, file="y")]]
X = {"x": "aba"}

TASK = Project(
    "patchset",
    "holdout",
    "编辑器内核。files 是虚拟路径到文本的映射，ops 是操作数组，结果包含最终 files 和各操作顺序对应的 statuses。只处理传入的虚拟文件。所有匹配都逐字符、区分大小写，不转换换行。保留未知操作返回 unsupported。",
    FILES,
    REFERENCE,
    (
        row("一次替换", [ONE], ["ok"], {"x": "aca"}, True),
        row(
            "原失败",
            [edit("q", "d"), edit(file="z"), ["copy"]],
            ["not_found", "missing", "unsupported"],
            X,
        ),
    ),
    (
        Stage(
            '升级 ["edit",路径,旧串,新串,可选模式]。先判断文件，缺失返回 missing。旧串为空或不存在返回 not_found。计算从左到右不重叠的出现位置，缺省模式仅在唯一时可以改，多个则 ambiguous；模式为整数 n 时只换第 n 个（从 1 开始，越界 not_found），模式 "all" 全换。每次成功返回 ok，失败不得改内容。',
            (
                row("歧义", [edit()], ["ambiguous"], X, True),
                row("指定出现", [edit("a", "", 2)], ["ok"], {"x": "ab"}, True),
                row("空匹配", [edit("", "!", "all")], ["not_found"], X),
                row(
                    "无效序号",
                    [edit("b", "z", 0), edit("a", "", 3), edit("b", "", -1)],
                    ["not_found"] * 3,
                    X,
                ),
                row("不递归替换", [edit("a", "aa", "all")], ["ok"], {"x": "aabaa"}),
                row(
                    "非重叠",
                    [edit("aa", "x", 2)],
                    ["ok"],
                    {"x": "aaxa"},
                    files={"x": "aaaaa"},
                ),
                row(
                    "保留换行",
                    [edit("\r\n", "|", "all")],
                    ["ok"],
                    {"x": "1|2\n3|"},
                    files={"x": "1\r\n2\n3\r\n"},
                ),
            ),
        ),
        Stage(
            '支持 ["move",原路径,目标路径] 和 ["batch",子操作数组]。移动依次检查源不存在返回 missing、目标已占用（含相同路径）返回 exists，成功移动内容并删除源，返回 ok。批次中仅支持 edit 与 move，按顺序看见前面的改动，其他子操作视为 unsupported。遇到首个失败则整批回滚并返回 [从0开始的失败下标,失败状态]，全部成功（含空批）返回 ok。',
            (
                row("移动后编辑", [TX], ["ok"], {"y": "bqb"}, True),
                row("移后回滚", [["batch", [MOVE, ONE]]], [[1, "missing"]], X, True),
                row(
                    "覆盖保护",
                    [MOVE, ["move", "x", "x"], ["move", "y", "z"]],
                    ["exists", "exists", "ok"],
                    {"x": "", "z": "Q"},
                    files={"x": "", "y": "Q"},
                ),
                row("源优先", [["move", "a", "x"]], ["missing"], X),
                row(
                    "仅本批回滚",
                    [ONE, ["batch", [ALL, ["copy"]]]],
                    ["ok", [1, "unsupported"]],
                    {"x": "aca"},
                ),
                row(
                    "内部首错", [["batch", [edit(), MOVE, ONE]]], [[0, "ambiguous"]], X
                ),
                row(
                    "空批和嵌套",
                    [["batch", []], ["batch", [["batch", []]]]],
                    ["ok", [0, "unsupported"]],
                    X,
                ),
            ),
        ),
        Stage(
            '顶层增加 ["undo"] 与 ["redo"]，分别按栈撤销和重做一次实际变更，成功 ok，无历史 empty。每个成功且最终文件映射发生变化的 edit、move 或整个 batch 记为一步，并清空重做栈。失败和无净变化的操作不记历史且保留重做栈。批次里 undo 和 redo 仍为 unsupported。',
            (
                row("一批一步", [TX, UNDO, UNDO], ["ok", "ok", "empty"], X, True),
                row("重做", [ONE, MOVE, UNDO, REDO], ["ok"] * 4, {"y": "aca"}, True),
                row(
                    "新分支",
                    [ONE, UNDO, ALL, REDO],
                    ["ok", "ok", "ok", "empty"],
                    {"x": "bbb"},
                ),
                row(
                    "失败后重做",
                    [MOVE, UNDO, ["batch", [ONE, edit()]], REDO],
                    ["ok", "ok", [1, "ambiguous"], "ok"],
                    {"y": "aba"},
                ),
                row(
                    "净变化为零",
                    [
                        MOVE,
                        UNDO,
                        ["batch", [MOVE, ["move", "y", "x"]]],
                        edit("b", "b"),
                        REDO,
                    ],
                    ["ok"] * 5,
                    {"y": "aba"},
                ),
                row(
                    "历史顺序",
                    [ONE, TX, UNDO, UNDO, REDO, REDO, REDO],
                    ["ok", "ok", "ok", "ok", "ok", "ok", "empty"],
                    {"y": "bcq"},
                ),
                row(
                    "批中撤销",
                    [TX, ["batch", [UNDO]], UNDO],
                    ["ok", [0, "unsupported"], "ok"],
                    X,
                ),
                row("空历史", [["batch", []], UNDO, REDO], ["ok", "empty", "empty"], X),
            ),
        ),
    ),
)
