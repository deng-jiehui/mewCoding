"""让检索结果把同口径的数字差异显式反馈给模型。"""

import json

import httpx
import pytest

from mewcode.web.research import Evidence

from .test_assistant import reply, run


def src(num, host, data):
    return Evidence(
        id=f"S{num}",
        title="报告",
        url=f"https://{host}/report",
        host=host,
        excerpt=data,
    )


@pytest.mark.parametrize(
    "t1,t2,conflict",
    [
        ("甲公司 2025 年营收增长率为 12%。", "甲公司2025年营收增长率为15％。", True),
        ("甲公司 2024 年营收增长率为 12%。", "甲公司2025年营收增长率为15%。", False),
        ("甲公司营收增长率为12%。", "乙公司营收增长率为15%。", False),
        ("甲公司营收增长率为12%。", "甲公司营收增长率为12%。", False),
        ("系统正式发布日期为2025-02-01。", "系统正式发布日期为2025年3月2日。", True),
        ("项目文档中的当前版本为 2.6.2。", "项目文档中的当前版本为2.6.3。", True),
    ],
)
def test_comparable_numbers_only(t1, t2, conflict):
    from mewcode.web.research import disagreements

    pair = [src(1, "a.example", t1), src(2, "b.example", t2)]
    assert bool(disagreements(pair)) is conflict
    pair[1].host = pair[0].host
    assert not disagreements(pair)


async def test_unresolved_conflict_triggers_cited_correction_not_cherry_picking():
    observed = []

    def handler(request):
        data = json.loads(request.content)
        if request.url.host != "llm.test":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "url": f"https://site{i}.example.org/data",
                            "title": "增长报告",
                            "content": f"甲公司2025年营收增长率为{rate}%。",
                        }
                        for i, rate in enumerate([12, 15])
                    ]
                },
            )
        last = data["messages"][-1]
        if len(data["messages"]) == 2:
            return reply(None, call={"queries": ["甲公司营收"]})
        if last["role"] == "tool":
            info = json.loads(last["content"])
            observed.append(info["disagreements"])
            assert "口径" in info["guidance"]
            return reply("增长率已确认是12% [S1]。")
        assert "不一致" in last["content"]
        return reply("一处给出 12% [S1]，另一处给出 15% [S2]。两者口径尚待核实。")

    answer = await run(handler, message="核实甲公司2025年营收增长率", search="required")
    assert observed and observed[0][0]["values"] == {"S1": "12%", "S2": "15%"}
    assert len(answer.citations) == 2 and "尚待核实" in answer.answer
