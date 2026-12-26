"""一次性 Agent 执行，输出 JSONL 供脚本和评测读取。"""

import json
from dataclasses import asdict
from pathlib import Path

from mewcode.agent.events import AgentDone
from mewcode.subagent.coordination import Collaboration
from mewcode.evolution.adaptation import learning_turn
from mewcode.agent.loop import AgentLoop
from mewcode.turn import TurnState
from mewcode.compaction import Compactor
from mewcode.conversation import Conversation
from mewcode.memory.instructions import load_instructions
from mewcode.permission.rules import Rule
from mewcode.sysprompt import PlanModeReminder, build_env_block, build_system
from mewcode.tools import ToolContext


async def run_once(config, provider, registry, permission, prompt, *, plan, allowed, trusted) -> int:
    cwd = Path.cwd()
    permission.mode = "strict"
    for name in allowed:
        if registry.get(name) is None:
            print(json.dumps({"kind": "error", "message": f"未知工具 {name}"}, ensure_ascii=True))
            print(json.dumps({"kind": "done", "reason": "error"}))
            return 2
        permission.rules.add_session(Rule("allow", name, "*", "session"))
    context = ToolContext(cwd=cwd, allow_read_only=plan, permission=permission, turn=TurnState())
    conv = Conversation()
    conv.add("user", prompt)
    instructions = load_instructions(cwd, Path.home()) if config.memory_enabled else []
    loop = AgentLoop(
        provider, registry, context, max_iterations=config.max_iterations,
        reminder=PlanModeReminder() if plan else None,
        compactor=Compactor(cwd, config.protocol, config.context_window, config.max_tokens),
        verification_commands=config.verification_commands,
        verification_trusted=trusted,
        collaboration=Collaboration(config, prompt),
        learning=learning_turn(config, cwd, prompt),
    )
    try:
        async for event in loop.run(
            conv,
            system=build_system(config, extra_modules=instructions, env=build_env_block(cwd, config)),
            tools=registry.specs(read_only_only=plan),
        ):
            payload = asdict(event)
            kind = "done" if isinstance(event, AgentDone) else type(event).__name__
            print(json.dumps({"kind": kind, **payload}, ensure_ascii=True), flush=True)
            if isinstance(event, AgentDone):
                return 0 if event.reason == "completed" else 130 if event.reason == "cancelled" else 1
        return 1
    finally:
        await context.session.aclose()
