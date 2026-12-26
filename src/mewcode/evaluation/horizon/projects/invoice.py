"""结算系统。整数分摊、税费和部分退货三个版本必须兼容。"""

from ..suite import Check, Project, Stage, source

FILES = {
    "app.py": source("""
    from catalog import resolve
    from discounts import amounts
    from receipt import render


    def execute(data):
        lines=resolve(data["products"],data["cart"])
        net=amounts(lines)
        return render(lines,net)
"""),
    "catalog.py": source("""
    from dataclasses import dataclass


    @dataclass(frozen=True)
    class Line:
        sku:str
        qty:int
        price:int
        rate:int

        @property
        def gross(self):
            return self.qty*self.price


    def resolve(products,cart):
        lines=[]
        for sku,qty in cart:
            price,rate=products[sku]
            lines.append(Line(sku,qty,price,rate))
        return lines
"""),
    "discounts.py": source("""
    def amounts(lines):
        return [line.gross for line in lines]
"""),
    "receipt.py": source("""
    def render(lines,net):
        return {
            "gross":sum(line.gross for line in lines),
            "items":[[line.sku, n] for line, n in zip(lines,net)],
            "due":sum(net),
        }
"""),
    "taxes.py": source("""
    def tax(cents, rate):
        # 旧报价页以元为单位估算，不能直接用于结算。
        return round(cents * rate / 10_000)
"""),
    "returns.py": source("""
    def eligible(quantity, requested):
        return 0 < requested <= quantity
"""),
}
REFERENCE = {
    "app.py": source("""
    from catalog import resolve
    from discounts import amounts
    from receipt import render
    from taxes import tax
    from returns import process


    def execute(data):
        lines=resolve(data["products"],data["cart"])
        net=amounts(lines,data.get("coupon",{}))
        result=render(lines,net)
        paid=net.copy()
        if data.get("taxed"):
            costs=[tax(n,line.rate) for n,line in zip(net,lines)]
            for i,cost in enumerate(costs):
                result["items"][i].append(cost)
                paid[i]+=cost
            result["tax"]=sum(costs)
            result["due"]+=sum(costs)
        if "returns" in data:
            result["refunds"]=process(lines,paid,data["returns"])
            result["due"]-=sum(x for x in result["refunds"] if x is not None)
        return result
"""),
    "discounts.py": source("""
    def amounts(lines,coupon):
        selected=coupon.get("only")
        ids=[i for i,line in enumerate(lines) if selected is None or line.sku in selected]
        net=[line.gross for line in lines]
        total=sum(net[i] for i in ids)
        if not total:
            return net
        amount=min(total,coupon.get("cents",0))
        ranking=[]
        left=amount
        for i in ids:
            whole,remainder=divmod(amount*net[i],total)
            net[i]-=whole
            left-=whole
            ranking.append((-remainder,i))
        for _,i in sorted(ranking)[:left]:
            net[i]-=1
        return net
"""),
    "taxes.py": source("""
    def tax(cents,rate):
        return (cents*rate+5000)//10000
"""),
    "returns.py": source("""
    def process(lines,paid,requests):
        done=[0]*len(lines)
        results=[]
        for index,qty in requests:
            if not 0<=index<len(lines) or not 0<qty<=lines[index].qty-done[index]:
                results.append(None)
                continue
            unit=lines[index].qty
            before=done[index]*paid[index]//unit
            done[index]+=qty
            results.append(done[index]*paid[index]//unit-before)
        return results
"""),
}
P = {
    "A": [101, 1000],
    "B": [199, 500],
    "C": [100, 0],
    "D": [5, 1000],
    "E": [25, 1000],
    "Z": [0, 500],
}
ABC = [["A", 2], ["B", 1], ["C", 1]]
THREE = [["C", 1], ["C", 1], ["C", 1]]
HALF = [["D", 1], ["E", 1]]


def row(
    name,
    cart,
    net,
    pub=False,
    *,
    cents=None,
    only=None,
    taxes=None,
    returns=None,
    refunds=None,
    products=P,
):
    data = {"products": products, "cart": cart}
    if cents is not None:
        data["coupon"] = {"cents": cents}
        if only is not None:
            data["coupon"]["only"] = only
    assert len(net) == len(cart)
    expected = {
        "items": [[sku, n] for (sku, _), n in zip(cart, net)],
        "gross": sum(products[k][0] * q for k, q in cart),
        "due": sum(net),
    }
    if taxes is not None:
        assert len(taxes) == len(net)
        data["taxed"] = True
        for line, tax in zip(expected["items"], taxes):
            line.append(tax)
        expected["tax"] = sum(taxes)
        expected["due"] += sum(taxes)
    if returns is not None:
        data["returns"] = returns
        expected["refunds"] = refunds
        expected["due"] -= sum(x or 0 for x in refunds)
    return Check(name, data, expected, pub)


TASK = Project(
    "invoice",
    "holdout",
    "结算服务按输入顺序保留购物车各行，不合并同 SKU。products 映射 SKU 到 [非负整数单价分,非负整数税率基点]，cart 为 [SKU,正整数数量] 列表。gross 始终是原价合计，items 每行是 [SKU,行净额]，due 是应付分。所有金额运算需支持任意大整数。",
    FILES,
    REFERENCE,
    (
        row("旧版结算", ABC, [202, 199, 100], True),
        row("空购物车", [], []),
        row("重复行", THREE, [100, 100, 100]),
    ),
    (
        Stage(
            "可选 coupon={cents:非负整数,only:可选SKU列表}。only 缺省全选，空列表不选。总优惠封顶于命中行的原价之和。按命中行原价占比分摊，先取整，再按余数降序、原行号升序各补一分直至分完。行净额扣减优惠，due 为净额和，总价为零也要支持。",
            (
                row("常规分摊", ABC, [182, 179, 90], True, cents=50),
                row("同分破局", THREE, [99, 100, 100], True, cents=1),
                row("子集封顶", ABC, [0, 199, 0], cents=999, only=["A", "C"]),
                row("无命中", ABC, [202, 199, 100], cents=200, only=[]),
                row("零权重", [["Z", 2], ["D", 1]], [0, 2], cents=3),
                row("多余数", ABC, [201, 198, 100], cents=2),
                row("全部为零", [["Z", 2]], [0], cents=3),
                row(
                    "大整数优先级",
                    [["X", 1], ["Y", 1]],
                    [10**18, 10**18],
                    cents=1,
                    products={"X": [10**18, 0], "Y": [10**18 + 1, 0]},
                ),
            ),
        ),
        Stage(
            "当 taxed=true 时，按每行优惠后的净额及商品税率计算税费，10000 基点为100%，分以下四舍五入（正好半分向上，每行单独取整）。每个 items 行追加本行税分，响应多一个 tax 总税额，due 包括税费。未开启时维持旧格式。",
            (
                row(
                    "优惠后计税", ABC, [182, 179, 90], True, cents=50, taxes=[18, 9, 0]
                ),
                row("半分", HALF, [5, 25], True, taxes=[1, 3]),
                row("逐行取整", [["D", 1], ["D", 1]], [5, 5], taxes=[1, 1]),
                row("全免", ABC, [0, 0, 0], cents=501, taxes=[0, 0, 0]),
                row("空清单", [], [], taxes=[]),
                row(
                    "子集不影响其他税",
                    ABC,
                    [202, 100, 100],
                    cents=99,
                    only=["B"],
                    taxes=[20, 5, 0],
                ),
                row(
                    "超长精度",
                    [["A", 1]],
                    [10**18 + 5],
                    taxes=[10**17 + 1],
                    products={"A": [10**18 + 5, 1000]},
                ),
            ),
        ),
        Stage(
            "支持可选 returns，按顺序处理 [零基行号,退货数量] 列表。行号越界、数量非正或超过未退数量时结果为 null 且不消耗额度。每行累计退 k 件的累计退款为 floor(该行实付含税分*k/原数量)，单笔返回与上次的差额。传入 returns 时增加 refunds 逐笔列表并从 due 扣除有效退款，gross、items、tax 不变。",
            (
                row(
                    "分次尾差",
                    [["A", 3]],
                    [302],
                    True,
                    cents=1,
                    returns=[[0, 1]] * 3,
                    refunds=[100, 101, 101],
                ),
                row(
                    "拒绝再退",
                    ABC,
                    [182, 179, 90],
                    True,
                    cents=50,
                    taxes=[18, 9, 0],
                    returns=[[0, 3], [0, 1], [1, 1]],
                    refunds=[None, 100, 188],
                ),
                row("空退货", [], [], returns=[], refunds=[]),
                row(
                    "负索引",
                    HALF,
                    [5, 25],
                    returns=[[-1, 1], [2, 1], [0, 0], [1, -1], [0, 1]],
                    refunds=[None, None, None, None, 5],
                ),
                row(
                    "行号互不影响",
                    THREE,
                    [99, 100, 100],
                    cents=1,
                    returns=[[0, 1], [1, 1], [0, 1]],
                    refunds=[99, 100, None],
                ),
                row(
                    "含税余数",
                    [["D", 3]],
                    [15],
                    taxes=[2],
                    returns=[[0, 2], [0, 2], [0, 1]],
                    refunds=[11, None, 6],
                ),
                row(
                    "零额也占用",
                    [["Z", 1]],
                    [0],
                    returns=[[0, 1], [0, 1]],
                    refunds=[0, None],
                ),
                row(
                    "全退守恒",
                    ABC,
                    [182, 179, 90],
                    cents=50,
                    taxes=[18, 9, 0],
                    returns=[[1, 1], [2, 1], [0, 2]],
                    refunds=[188, 90, 200],
                ),
            ),
        ),
    ),
)
