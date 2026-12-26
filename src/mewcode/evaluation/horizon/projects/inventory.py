"""仓储服务从单仓升级到预留、释放和批量事务。"""

from ..suite import Check, Project, Stage, source

FILES = {
    "app.py": source("""
        from ledger import apply
        from report import render


        def execute(data):
            stock = dict(data["stock"])
            errors = []
            for index, action in enumerate(data["actions"]):
                if not apply(stock, action):
                    errors.append(index)
            return render(stock, errors)
    """),
    "ledger.py": source("""
        def apply(stock, action):
            op, sku, count = action
            if op == "add" and count > 0:
                stock[sku] = stock.get(sku, 0) + count
                return True
            if op == "take" and 0 < count <= stock.get(sku, 0):
                stock[sku] -= count
                return True
            return False
    """),
    "report.py": source("""
        def render(stock, errors):
            return {"stock": stock, "errors": errors}
    """),
}
REFERENCE = {
    "app.py": source("""
        from ledger import apply
        from report import render


        def execute(data):
            stock, holds, errors = dict(data["stock"]), {}, []
            for idx, action in enumerate(data["actions"]):
                s, h = stock.copy(), holds.copy()
                parts = action[1] if action[0]=="batch" else [action]
                if all(apply(s, h, sub) for sub in parts):
                    stock, holds = s,h
                else:
                    errors.append(idx)
            return render(stock, errors, holds, data.get("audit", False))
    """),
    "ledger.py": source("""
        def apply(stock, holds, action):
            op, *args = action
            if op in ("commit","cancel"):
                key = args[0]
                if key not in holds:
                    return False
                sku, n = holds.pop(key)
                if op=="cancel":
                    stock[sku]+=n
                return True
            if op=="hold":
                key, sku, count = args
                if key in holds or not 0<count<=stock.get(sku,0):
                    return False
                holds[key]=[sku,count]
                stock[sku]-=count
                return True
            _, sku, count = action
            if op=="add" and count>0:
                stock[sku]=stock.get(sku,0)+count
                return True
            if op=="take" and 0<count<=stock.get(sku,0):
                stock[sku]-=count
                return True
            return False
    """),
    "report.py": source("""
        def render(stock,errors,holds,audit):
            result={"stock":stock,"errors":errors}
            if audit:
                result["holds"]=holds
            return result
    """),
}


def row(name, actions, end, errors=(), holds=None, public=False):
    data = {"stock": {"A": 5}, "actions": actions}
    expected = {"stock": end, "errors": list(errors)}
    if holds is not None:
        data["audit"] = True
        expected["holds"] = holds
    return Check(name, data, expected, public)


H = ["hold", "r", "A", 3]
C = ["cancel", "r"]
F = ["commit", "r"]
T = ["take", "A", 4]
B = ["add", "B", 2]
RES = {"r": ["A", 3]}
TASK = Project(
    "inventory",
    "dev",
    "小仓库按序处理库存操作。stock 是可用量，errors 是所有失败操作的从零开始的下标。失败不改变状态，继续下一条。",
    FILES,
    REFERENCE,
    (
        row("旧出库", [T], {"A": 1}, public=True),
        row("旧拒绝和扩品", [T, T, B], {"A": 1, "B": 2}, [1]),
    ),
    (
        Stage(
            '增加预留 ["hold",id,sku,正整数数量]，从可用量扣减，记录 id 对应 [sku,数量]。已有 id、数量非正或库存不足则拒绝。输入 audit=true 时结果多一个 holds 字段，返回所有当前预留，没有时为空对象。',
            (
                row("预留展示", [H], {"A": 2}, holds=RES, public=True),
                row("锁定阻止出库", [H, T], {"A": 2}, [1], public=True),
                row("重复标识", [H, ["hold", "r", "A", 1]], {"A": 2}, [1], RES),
                row("拒绝负数", [["hold", "q", "A", -1]], {"A": 5}, [0], {}),
                row(
                    "新增商品预留",
                    [B, ["hold", "x", "B", 2]],
                    {"A": 5, "B": 0},
                    holds={"x": ["B", 2]},
                ),
            ),
        ),
        Stage(
            '实现取消预留 ["cancel",id]，释放库存并移除预留。确认发货 ["commit",id] 只移除预留，不再扣库存。两个操作都拒绝未知或已处理的 id，处理完成的 id 可以再次用于 hold。',
            (
                row("取消释放", [H, C, T], {"A": 1}, holds={}, public=True),
                row("提交去重", [H, F, F], {"A": 2}, [2], {}, True),
                row("未命中继续", [C, H, F, C], {"A": 2}, [0, 3]),
                row("重复利用", [H, C, H], {"A": 2}, holds=RES),
                row(
                    "未完成单据保留",
                    [H, ["hold", "s", "A", 2], F],
                    {"A": 0},
                    holds={"s": ["A", 2]},
                ),
            ),
        ),
        Stage(
            '支持 ["batch", 操作数组] 原子批次，内部按顺序执行既有操作，不嵌套。任意失败就回滚该批次的库存与预留，只记外层下标。空批次成功。后续外层操作继续。',
            (
                row(
                    "批次成功", [["batch", [H, C, T]]], {"A": 1}, holds={}, public=True
                ),
                row("批次回滚", [["batch", [H, T]]], {"A": 5}, [0], {}, True),
                row("旧预留恢复", [H, ["batch", [C, C]], F], {"A": 2}, [1], {}),
                row("后续仍执行", [T, ["batch", [B, H]], B], {"A": 1, "B": 2}, [1], {}),
                row(
                    "组合顺序",
                    [["batch", []], ["batch", [H, F]], ["batch", [H]]],
                    {"A": 2},
                    [2],
                    {},
                ),
            ),
        ),
    ),
)
