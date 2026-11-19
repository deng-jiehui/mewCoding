"""T3 完整请求预算估算。"""

from mewcode.compaction.estimate import TokenEstimator
from mewcode.providers.base import Message, ReminderBlock, TextBlock, ToolSpec


def test_estimate_request_includes_system_tools_and_reminder():
    estimator = TokenEstimator("openai", 1000, 100)
    messages = [Message("user", "abc")]
    tools = [ToolSpec("read", "read file", {"type": "object"})]

    base = estimator.estimate(messages)
    total = estimator.estimate_request(
        messages, system="system", tools=tools, reminder="contract",
    )

    assert total > base
    assert estimator.remaining_input(total, margin=10) == 1000 - 100 - 10 - total


def test_dynamic_request_prefix_invalidates_usage_anchor():
    estimator = TokenEstimator("openai", 1000, 100)
    messages = [Message("user", "old")]
    estimator.observe(
        {"input_tokens": 50}, len(messages),
        messages=messages,
        system="system", tools=[], reminder="old reminder",
    )

    same = estimator.estimate_request(
        messages, system="system", tools=[], reminder="old reminder",
    )
    changed = estimator.estimate_request(
        messages, system="system", tools=[], reminder="new reminder",
    )

    assert same == 50
    assert changed != 50
