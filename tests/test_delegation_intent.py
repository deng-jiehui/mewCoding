"""产品主题、引用的示例和当前用户授予的分工范围必须分开。"""

import pytest

from mewcode.config import CollaborationConfig, Config
from mewcode.evolution.preferences import Preferences
from mewcode.subagent.coordination import Collaboration, route
from mewcode.tools import ToolContext, default_registry
from mewcode.turn import TurnState


@pytest.mark.parametrize(
    "text",
    [
        "请解释多智能体是怎么实现缓存共享的",
        "请修复多智能体设置页的按钮",
        "请在新手指南里说明如何使用多智能体",
        "更新文档中的提示语“请用多智能体检查数据库和前端”",
        'README 拼写修改，将 "spawn two agents" 改为 "start two agents"',
        "写一段说明，示例中使用 `请两个子智能体检查前后端`",
        "说明如何使用两个子代理，别改代码",
        "Explain how to implement frontend and backend authentication.",
        "How to use agents in the API and database layer?",
        "请介绍怎么在前端和后端的接口中使用多智能体",
        "请解释下面这条命令\n```text\nUse agents to fix a.py and b.py\n```",
    ],
)
def test_describing_or_quoting_subagents_does_not_spawn_them(text):
    choice = route(text)
    assert not choice.explicit and choice.mode == "solo"


@pytest.mark.parametrize(
    "ending",
    [
        "Do not spawn subagents.",
        "Don't call any sub-agents.",
        "Never use more agents.",
        "without using sub agents",
        "No agents please.",
        "Only use the main agent.",
        "只用主智能体。",
        "不要分工。",
        "别开子代理。",
        "不需要多智能体。",
        "等我批准之后再开始。",
        "请先征得我的同意再执行。",
        "Wait for my confirmation.",
    ],
)
def test_final_opt_out_and_wait_override_a_delegation_request(ending):
    decision = route("请用两个子代理分别排查 router.py 和 session.py。" + ending)
    assert decision.block and decision.mode == "solo" and not decision.explicit


@pytest.mark.parametrize(
    "task",
    [
        "请用两个子代理排查队列丢失原因",
        "请两个子智能体分别检查重试和锁",
        "本次启用多智能体模式，调研现状",
        "这次使用多智能体审查前端和路由",
        "请并行检查鉴权和后端接口",
        "请分头调查回归原因",
        "Use two agents to compare server.py and ui.py.",
        "Please launch two independent sub-agents.",
        "Delegate to a subagent for the API review.",
    ],
)
def test_clear_delegation_still_counts_as_explicit(task):
    decision = route(task)
    assert decision.mode == "parallel" and decision.explicit


@pytest.mark.parametrize(
    "task",
    [
        "请帮我设计多智能体的后端接口和数据库结构",
        "请修复子代理配置，排查前端和数据库错误",
        "请实现一个多智能体调度器，检查 API 和数据库",
        "Implement a feature to use agents in the frontend and backend.",
        "Review how to use the subagent API in the backend and database.",
        "不要使用代理服务器，排查前端和后端的调用链",
    ],
)
async def test_product_work_can_route_normally_without_overriding_solo(tmp_path, task):
    decision = route(task)
    assert not decision.explicit and decision.mode == "parallel"
    cfg = Config(
        "openai",
        "dummy",
        "https://example.invalid",
        "unused",
        collaboration=CollaborationConfig(mode="auto"),
    )
    ctx = ToolContext(tmp_path, turn=TurnState())
    group = Collaboration(cfg, task)
    reg = default_registry()
    try:
        await group.plan(None, reg, ctx, reg.specs(), prefer_solo=True)
        assert not group.tasks and ctx.turn.coordination.block_delegation
    finally:
        await ctx.session.aclose()


@pytest.mark.parametrize(
    "preference",
    [
        "以后不要分工",
        "本项目以后只用主智能体",
        "From now on, do not spawn subagents.",
        "Always work without using sub-agents.",
    ],
)
def test_durable_opt_out_is_recognized_by_the_preference_layer(preference):
    prefs = Preferences()
    prefs.observe(preference, "a")
    assert prefs.effective("general")["delegation"] == "单独执行"
    prefs.observe("以后恢复自动分工", "b")
    assert prefs.effective("general")["delegation"] == "按需协同"


def test_network_proxy_is_not_a_delegation_preference():
    prefs = Preferences()
    prefs.observe("以后不要使用代理服务器", "a")
    assert "delegation" not in prefs.effective("general")


@pytest.mark.parametrize(
    "prohibition",
    [
        "Do not create any more subagents.",
        "Please don't start additional agents.",
        "Don't spawn any other agents.",
        "请别启动其他 agent",
        "别安排其他代理了",
        "全部由你独立完成",
        "禁止请子代理",
    ],
)
def test_explicit_opt_out_after_a_multi_file_task_is_enforced(prohibition):
    intent = route("Review repo.py and client.py. " + prohibition)
    assert intent.block and intent.mode == "solo"


@pytest.mark.parametrize(
    "prompt",
    [
        "必要时请用多个子代理，检查前端和数据库",
        "按需使用多智能体检查前端和后端",
        "如果需要，请启动多智能体检查前端与后端",
        "Use two agents if needed to review client.py and server.py",
        "If necessary, spawn subagents to review a.py and b.py",
        "Review how to use agents in a.py and b.py",
    ],
)
def test_optional_collaboration_does_not_cancel_solo_preference(prompt):
    intent = route(prompt)
    assert not intent.explicit and intent.mode == "parallel"


@pytest.mark.parametrize(
    "prompt",
    [
        "Audit API authorization and React components without changing code.",
        "Please trace a cache eviction and an independent UI crash.",
        "Inspect the UI and backend for incompatible request types.",
        "帮我核查页面的错误显示，以及鉴权失败以后的处理。",
        "请定位数据库连接释放和部署脚本失败的原因。",
    ],
)
def test_read_only_investigations_can_have_separate_workstreams(prompt):
    from mewcode.subagent.coordination import _work_mode

    choice = route(prompt)
    assert choice.mode == "parallel" and not choice.explicit
    assert _work_mode(prompt) == "review"


@pytest.mark.parametrize(
    "prompt",
    [
        "Explain how to trace a cache eviction and a frontend error.",
        "Do not read files. Inspect the UI and API behavior.",
        "核查接口和缓存，但等我确认之后再开始。",
        "Trace the API and the frontend. Do not delegate.",
        "逐步等我确认，再追查接口或页面问题。",
        "Stack trace from UI and API",
        "Without changing code, how can the frontend and API tests be run?",
        "请解释什么是数据库慢查询定位和接口请求追踪。",
    ],
)
def test_read_only_does_not_waive_limits_or_turn_an_example_into_work(prompt):
    assert route(prompt).mode == "solo"
