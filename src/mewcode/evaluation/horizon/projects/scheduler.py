"""事件调度器。依赖、资源和重试的时间语义。"""

from ..suite import Check, Project, Stage, source

FILES = {
    "app.py": source("""
    from parse import load
    from schedule import plan
    from output import render


    def execute(data):
        jobs = load(data["jobs"])
        rows = plan(jobs)
        return render(rows)
"""),
    "parse.py": source("""
    from dataclasses import dataclass


    @dataclass
    class Job:
        name:str
        duration:int


    def load(rows):
        return [Job(row["id"],row["duration"]) for row in rows]
"""),
    "schedule.py": source("""
    def plan(jobs):
        clock=0
        rows=[]
        for job in jobs:
            rows.append((job.name,clock,clock+job.duration))
            clock+=job.duration
        return rows
"""),
    "output.py": source("""
    def render(rows):
        return {"runs":[list(row) for row in rows],
                "end":max((row[2] for row in rows),default=0)}
"""),
}
REFERENCE = {
    "app.py": source("""
    from parse import load
    from schedule import plan
    from output import render


    def execute(data):
        rows=plan(load(data["jobs"]),data.get("workers",1))
        return render(rows) if rows is not None else {"error":"dependency"}
"""),
    "parse.py": source("""
    def load(rows):
        return [{**row,"failed":0,"ready":0} for row in rows]
"""),
    "schedule.py": source("""
    def plan(jobs,workers):
        done=set()
        running=[]
        waiting=list(jobs)
        t=0
        result=[]
        while waiting or running:
            later=[]
            for finish,job in running:
                if finish!=t:
                    later.append((finish,job))
                elif job["failed"]<job.get("fail",0):
                    job["failed"]+=1
                    job["ready"]=t+job.get("delay",0)
                    waiting.append(job)
                else:
                    done.add(job["id"])
            running=later
            ready=[job for job in waiting if job["ready"]<=t and set(job.get("after",[]))<=done]
            ready.sort(key=lambda job:(-job.get("priority",0),jobs.index(job)))
            for job in ready[:workers-len(running)]:
                waiting.remove(job)
                finish=t+job["duration"]
                running.append((finish,job))
                result.append([job["id"],t,finish])
            ticks=[end for end,_ in running]
            ticks.extend(j["ready"] for j in waiting if j["ready"]>t)
            if not ticks:
                return None if waiting else result
            t=min(ticks)
        return result
"""),
}


def job(key, d=1, after="", **kw):
    return {"id": key, "duration": d, **({"after": list(after)} if after else {}), **kw}


def row(name, jobs, plan, pub=False, workers=None):
    data = {"jobs": jobs}
    if workers is not None:
        data["workers"] = workers
    expected = {"error": "dependency"}
    if plan is not None:
        expected = {"runs": plan, "end": max((r[2] for r in plan), default=0)}
    return Check(name, data, expected, pub)


A = job("A", 2)
B = job("B")
C = job("C", 1, "AB")
F = job("A", 2, fail=1, delay=3)
TASK = Project(
    "scheduler",
    "holdout",
    "批处理作业排程器。jobs 中每项的 id 唯一，duration 是正整数。时刻从 0 开始，任务不可抢占。返回 runs 按开始执行顺序列出 [id,开始,结束]，end 是全部完成时间。保持旧输入行为。",
    FILES,
    REFERENCE,
    (
        row("顺序运行", [A, B], [["A", 0, 2], ["B", 2, 3]], True),
        row("空输入", [], []),
        row("名称顺序不是优先级", [B, A], [["B", 0, 1], ["A", 1, 3]]),
    ),
    (
        Stage(
            "jobs 的可选 after 字符串数组指定所有前置作业。每次选择依赖均已成功的最靠前输入，完成后重新选。任意缺失依赖或环都仅返回 {error:'dependency'}，不能返回部分结果。重复依赖只算一次。",
            (
                row(
                    "依赖在后", [C, A, B], [["A", 0, 2], ["B", 2, 3], ["C", 3, 4]], True
                ),
                row("无效引用", [C, A], None, True),
                row("自环", [job("A", 1, "A")], None),
                row("互相等待", [B, job("C", 1, "A"), job("A", 1, "C")], None),
                row(
                    "重复依赖优先",
                    [job("C", 1, "AA"), A, B],
                    [["A", 0, 2], ["C", 2, 3], ["B", 3, 4]],
                ),
            ),
        ),
        Stage(
            "增加正整数 workers，默认 1。每个事件时刻先同时结算全部完工，再把空闲工位尽量填满。所有就绪任务按整数 priority（默认0，可负）降序、原输入下标升序开工。禁止为未来的高优先级任务预留工位。",
            (
                row(
                    "并发", [A, B, C], [["A", 0, 2], ["B", 0, 1], ["C", 2, 3]], True, 2
                ),
                row(
                    "优先级",
                    [A, job("B", priority=1)],
                    [["B", 0, 1], ["A", 1, 3]],
                    True,
                ),
                row(
                    "同刻释放",
                    [job("D", 1, "AB", priority=2), C, job("A"), B],
                    [["A", 0, 1], ["B", 0, 1], ["D", 1, 2], ["C", 1, 2]],
                    workers=2,
                ),
                row(
                    "忽略未就绪高优先级",
                    [job("C", 1, "A", priority=3), A, B, job("D", 3, priority=-1)],
                    [["A", 0, 2], ["B", 0, 1], ["D", 1, 4], ["C", 2, 3]],
                    workers=2,
                ),
                row("多工位也拒绝环", [job("A", 1, "A"), B], None, workers=3),
            ),
        ),
        Stage(
            "每个作业可有非负整数 fail 和 delay，默认均0。前 fail 次运行在结束时失败，释放工位，经过 delay 个时间单位后按原优先级和输入下标重新排队，下一次成功。全部尝试都计入 runs，依赖方必须等到成功。时间可能非常大，请直接跳到下一事件。",
            (
                row("冷却", [F, B], [["A", 0, 2], ["B", 2, 3], ["A", 5, 7]], True),
                row(
                    "阻塞依赖",
                    [F, job("B", 1, "A")],
                    [["A", 0, 2], ["A", 5, 7], ["B", 7, 8]],
                    True,
                    2,
                ),
                row(
                    "原顺序重试",
                    [job("A", fail=2), B],
                    [["A", 0, 1], ["A", 1, 2], ["A", 2, 3], ["B", 3, 4]],
                ),
                row(
                    "空出工位再次加入",
                    [F, job("B", 9), C],
                    [["A", 0, 2], ["B", 0, 9], ["A", 5, 7], ["C", 9, 10]],
                    workers=2,
                ),
                row(
                    "冷却中不得抢占",
                    [F, job("B", 7)],
                    [["A", 0, 2], ["B", 2, 9], ["A", 9, 11]],
                ),
                row(
                    "大跨度",
                    [job("T", 1, fail=1, delay=10**9)],
                    [["T", 0, 1], ["T", 10**9 + 1, 10**9 + 2]],
                ),
            ),
        ),
    ),
)
