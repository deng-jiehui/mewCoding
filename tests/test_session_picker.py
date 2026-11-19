"""会话选择弹窗：真实按键输入验证选择和取消。"""

import asyncio
from pathlib import Path

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from mewcode.memory.session import SessionMeta


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ("\x1b[B \t\r", "second"),
        ("\t\t\r", None),
        ("\x1b", None),
        ("\x03", None),
    ],
)
async def test_session_picker_keyboard(keys, expected):
    from mewcode.tui.session_picker import select_session

    candidates = [
        SessionMeta("first", Path("first.jsonl"), 100, 1, "第一个会话"),
        SessionMeta("second", Path("second.jsonl"), 100, 2, "第二个会话"),
    ]
    with create_pipe_input() as pipe:
        with create_app_session(input=pipe, output=DummyOutput()):
            pipe.send_text(keys)
            selected = await asyncio.wait_for(select_session(candidates), 3)
    assert selected == expected
