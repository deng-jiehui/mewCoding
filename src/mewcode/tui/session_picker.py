"""会话恢复歧义的终端选择弹窗。"""

from __future__ import annotations

import time

from prompt_toolkit.key_binding import KeyBindings, merge_key_bindings
from prompt_toolkit.shortcuts import radiolist_dialog

from mewcode.memory.session import SessionMeta


async def select_session(candidates: list[SessionMeta]) -> str | None:
    """展示固定候选快照；返回完整 ID，取消时不恢复任何会话。"""
    if not candidates:
        return None
    values = [
        (
            m.id,
            f"{m.title or '（空会话）'}  · {m.msg_count} 条消息\n"
            f"{m.id}  "
            f"{time.strftime('%m-%d %H:%M:%S', time.localtime(m.mtime))}",
        )
        for m in candidates
    ]
    dialog = radiolist_dialog(
        title="选择要恢复的会话",
        text="找到多个候选会话，请选择：\n"
        "↑↓ 移动，空格选中，Tab 切换按钮，Enter 确认；Esc 取消。",
        values=values,
        ok_text="恢复",
        cancel_text="取消",
    )
    bindings = KeyBindings()

    @bindings.add("escape", eager=True)
    @bindings.add("c-c")
    @bindings.add("c-d")
    def cancel(event) -> None:
        event.app.exit(result=None)

    dialog.key_bindings = merge_key_bindings(
        [dialog.key_bindings, bindings]
    )
    try:
        return await dialog.run_async()
    except (EOFError, KeyboardInterrupt):
        return None
