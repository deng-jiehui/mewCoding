"""路线从可达性升级到带状态的约束寻路。"""

from ..suite import Check, Project, Stage, source

FILES = {
    "app.py": source("""
    from graph import adjacency
    from pathfinder import find
    from response import result


    def execute(data):
        graph = adjacency(data["roads"])
        route = find(graph, data["start"], data["end"])
        return result(route)
"""),
    "graph.py": source("""
    def adjacency(roads):
        graph = {}
        for a, b, distance in roads:
            graph.setdefault(a, []).append((b, distance))
        return graph
"""),
    "pathfinder.py": source("""
    from collections import deque


    def find(graph, start, end):
        queue = deque([([start], 0)])
        visited = {start}
        while queue:
            path, distance = queue.popleft()
            if path[-1] == end:
                return path, distance
            for other, cost in graph.get(path[-1], []):
                if other not in visited:
                    queue.append((path + [other], distance + cost))
                    visited.add(other)
"""),
    "response.py": source("""
    def result(route):
        if route is None:
            return None
        return {"path": route[0], "cost": route[1]}
"""),
}
REFERENCE = {
    "app.py": source("""
    from graph import adjacency
    from pathfinder import find, cheapest
    from response import result


    def execute(data):
        graph=adjacency(data["roads"])
        if data.get("mode")=="cost":
            return result(cheapest(graph,data))
        return result(find(graph,data["start"],data["end"]))
"""),
    "pathfinder.py": FILES["pathfinder.py"]
    + source("""
    import heapq


    def cheapest(graph,data):
        stops=data.get("via",[])
        avoid=set(data.get("avoid",[]))
        limit=data.get("max_edges")
        queue=[(0,0,[data["start"]],0)]
        seen=set()
        while queue:
            distance,hops,path,index=heapq.heappop(queue)
            node=path[-1]
            if node in avoid:
                continue
            if index<len(stops) and node==stops[index]:
                index+=1
            key=(node,index,hops if limit is not None else None)
            if key in seen:
                continue
            seen.add(key)
            if node==data["end"] and index==len(stops):
                return path,distance
            if limit is not None and hops>=limit:
                continue
            for other,cost in graph.get(node,[]):
                heapq.heappush(queue,(distance+cost,hops+1,path+[other],index))
"""),
}
AB = ["A", "B", 2]
BD = ["B", "D", 1]
AD = ["A", "D", 6]
AC = ["A", "C", 1]
CD = ["C", "D", 2]
BA = ["B", "A", 3]
BASE = [AD, AC, CD, AB, BD]


def test(
    name, roads, path, cost=0, pub=False, start="A", end="D", mode="cost", **options
):
    data = {"roads": roads, "start": start, "end": end, **options}
    if mode:
        data["mode"] = mode
    return Check(
        name, data, None if not path else {"path": list(path), "cost": cost}, pub
    )


TASK = Project(
    "routes",
    "dev",
    "路径规划输入 roads 为 [起点,终点,正整数距离] 的列表，单向边可重复。start、end 和节点名是字符串。没有路径返回 null。保留缺省模式下原有最少边数优先、按输入顺序破同分的语义。",
    FILES,
    REFERENCE,
    (
        test("旧版直达", BASE, "AD", 6, True, mode=None),
        test("旧版同分顺序", BASE[1:], "ACD", 3, mode=None),
        test("孤点", [], None, mode=None),
    ),
    (
        Stage(
            '增加 mode="cost"，按路径总距离、边数、整条节点序列字典序依次升序选最小，仍返回 path 和 cost。需要支持环、重复边和起点等于终点。',
            (
                test("绕路更便宜", BASE, "ABD", 3, True),
                test("按边数", BASE + [["A", "D", 3]], "AD", 3, True),
                test("平行道路", [["A", "D", 8], AD], "AD", 6),
                test("回路", [AB, BA, BD], "ABD", 3),
                test("方向性", [AB, BD], None, start="D", end="A"),
                test("原地", [], "A", end="A"),
            ),
        ),
        Stage(
            "仅 cost 模式增加 avoid 禁用节点列表，连起点、终点都不得经过。可选非负整数 max_edges 限定总边数不超过该值，在可行方案中按原顺序选最优。",
            (
                test("禁行", BASE, "ACD", 3, True, avoid=["B"]),
                test("只走一条", BASE, "AD", 6, True, max_edges=1),
                test("终点关闭", BASE, None, avoid=["D"]),
                test("起点关闭", [], None, avoid=["A"], end="A"),
                test("零边", BASE, None, max_edges=0),
                test(
                    "保留较贵前缀",
                    [["A", "X", 1], ["X", "B", 1], ["A", "B", 4], BD],
                    "ABD",
                    5,
                    max_edges=2,
                ),
            ),
        ),
        Stage(
            "仅 cost 模式增加有序 via 节点数组。路径必须按顺序依次经过，可回到访问过的节点。起终点也计入经过，一次到达最多消费一个 via 元素，可提前经过终点。前两轮限制对整条路径生效。",
            (
                test("指定绕行", BASE, "ACD", 3, True, via=["C"]),
                test("回到起点", [AB, BA, AD], "ABAD", 11, True, via=["B", "A"]),
                test("重复访问", [AB, BA, BD], "ABABD", 8, via=["B", "B"]),
                test("边界节点", BASE, "ABD", 3, via=["A", "D"]),
                test("整程约束", [AB, BA, AD], None, via=["B", "A"], max_edges=2),
                test("提前到站", [AD, ["D", "B", 1], BD], "ADBD", 8, via=["B"]),
                test("途经冲突", BASE, None, via=["C"], avoid=["C"]),
            ),
        ),
    ),
)
