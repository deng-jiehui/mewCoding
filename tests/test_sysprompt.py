"""sysprompt 单测：模块顺序、缓存标记、env 块、可选模块。"""

from mewcode.config import Config
from mewcode.providers.base import SystemBlock
from mewcode.sysprompt import (
    FIXED_MODULES,
    PlanModeReminder,
    PromptModule,
    build_system,
)
from mewcode.sysprompt.reminders import REMINDER_FULL_EVERY


def cfg(**kw):
    return Config(
        protocol="anthropic",
        model="m",
        base_url="u",
        api_key="k",
        **kw,
    )


def test_fixed_modules_order_and_cache():
    blocks = build_system(cfg(), env="ENV")
    # 前 7 块 = 固定模块，有序
    keys = [m.key for m in FIXED_MODULES]
    assert keys == [
        "identity", "constraints", "task_mode", "action", "tools", "tone",
        "output",
    ]
    assert all(b.cache for b in blocks[:7])
    # env 块在固定模块之后，不缓存
    assert blocks[7].text == "ENV" and not blocks[7].cache


def test_custom_instruction_appended_after_env():
    blocks = build_system(cfg(system_prompt="少说话"), env="ENV")
    assert len(blocks) == 9
    assert "自定义指令" in blocks[-1].text and "少说话" in blocks[-1].text
    assert not blocks[-1].cache


def test_extra_modules_slot():
    skill = PromptModule("skill", "SKILL!", cache=False)
    blocks = build_system(cfg(), extra_modules=[skill], env="ENV")
    assert blocks[-1].text == "SKILL!"


def test_env_block_built_when_not_injected():
    blocks = build_system(cfg())
    env = blocks[7].text
    assert "工作目录" in env and "后端" in env and "anthropic" in env
    assert "平台:" in env and "日期:" in env
    # 宿主 Python 不能作为项目解释器信息提供给模型。
    assert "Python:" not in env
    assert "项目解释器、依赖和测试命令以项目配置及实际执行结果为准" in env


def test_plan_reminder_cadence():
    p = PlanModeReminder()
    out = [p.reminder_for(i + 1) for i in range(REMINDER_FULL_EVERY + 1)]
    assert "PLAN MODE" in out[0] and "分步实施计划" in out[0]  # 首轮完整
    for r in out[1 : REMINDER_FULL_EVERY - 1]:
        assert "PLAN MODE 生效中" in r                         # 中间轮精简
    assert "分步实施计划" in out[REMINDER_FULL_EVERY - 1]      # 第5轮重发完整
    assert "PLAN MODE 生效中" in out[REMINDER_FULL_EVERY]      # 第6轮回精简
