"""内置命令装配：11 条 handler，闭包捕获 env，handler 只收 (host, args)。"""

from __future__ import annotations

import time
from pathlib import Path

from mewcode.commands.base import Command, CommandEnv, CommandHost
from mewcode.commands.registry import CommandRegistry
from mewcode.compaction import Compactor
from mewcode.providers.base import ReminderBlock

_MODES = ("strict", "default", "permissive")


def register_builtins(reg: CommandRegistry, env: CommandEnv) -> None:
    async def help_(host: CommandHost, args: str) -> None:
        lines = reg.help_lines()
        host.show("可用命令：\n" + "\n".join(lines))

    async def compact(host: CommandHost, args: str) -> None:
        _, cevs = await env.compactor.before_request(
            env.conv, env.provider, manual=True
        )
        for ce in cevs:
            host.show(f"  · 压缩[{ce.kind}]: {ce.detail}", "dim")

    async def clear(host: CommandHost, args: str) -> None:
        if env.session_store is not None:
            env.session_store.new_session()  # 旧档封存
        if env.skill_manager is not None:
            env.skill_manager.clear_active()  # 顺带复位激活 skill
        env.conv.clear()
        if env.tool_ctx is not None:
            env.tool_ctx.turn = None
        env.compactor = Compactor(
            Path.cwd(), env.config.protocol,
            env.config.context_window, env.config.max_tokens,
        )
        host.show("历史已清空", "dim")

    async def plan(host: CommandHost, args: str) -> None:
        host.set_plan(True)
        host.show("已进入计划模式（只读工具）· /do 退出", "dim")

    async def do(host: CommandHost, args: str) -> None:
        host.set_plan(False)
        host.show("已退出计划模式，恢复全部工具", "dim")

    async def session(host: CommandHost, args: str) -> None:
        store = env.session_store
        if store is None:
            host.show("会话存档已禁用（session_persist=false）", "warn")
            return
        if not args:
            metas = store.list_sessions()
            if not metas:
                host.show("没有可恢复的会话", "dim")
                return
            lines = [
                f"{i + 1}. {m.id}  "
                f"{time.strftime('%m-%d %H:%M', time.localtime(m.mtime))}"
                f"  {m.msg_count}条  {m.title}"
                for i, m in enumerate(metas)
            ]
            host.show("可恢复会话（/session N 或 id 前缀）：\n" + "\n".join(lines))
            return
        loaded = store.load(args)
        if loaded is None:
            host.show(f"找不到会话 {args}", "warn")
            return
        msgs, path, warns = loaded
        turns = store.turns(path.stem)
        store.new_session()  # 封存旧档，换新文件续写
        for turn in turns:
            store.save_turn(turn)
        if env.tool_ctx is not None:
            env.tool_ctx.turn = turns[-1] if turns else None
        env.conv.replace_range(0, len(env.conv.messages), msgs)
        gap_h = (time.time() - path.stat().st_mtime) / 3600
        if gap_h > 12:
            span = f"{gap_h / 24:.0f} 天" if gap_h > 24 else f"{gap_h:.0f} 小时"
            env.conv.add("user", [ReminderBlock(
                f"本次会话恢复自 {span} 前，注意上下文时效"
            )])
        for w in warns:
            host.show(f"  · {w}", "warn")
        _, cevs = await env.compactor.before_request(env.conv, env.provider)
        for ce in cevs:
            host.show(f"  · 压缩[{ce.kind}]: {ce.detail}", "dim")
        host.show(f"已恢复会话 {path.stem}（{len(msgs)} 条消息）", "dim")

    async def learn(host: CommandHost, args: str) -> None:
        import sqlite3

        from mewcode.evolution.adaptation import LocalLearning

        cwd = env.tool_ctx.cwd if env.tool_ctx else Path.cwd()
        if not env.config.memory_enabled or not env.config.adaptive_learning:
            host.show("自适应学习已关闭", "dim")
            return
        try:
            host.show(LocalLearning(Path.home(), cwd).control(args))
        except (OSError, sqlite3.Error, ValueError) as error:
            host.show(str(error), "warn")

    async def memory(host: CommandHost, args: str) -> None:
        if env.note_store is None:
            host.show("记忆功能已禁用（memory_enabled=false）", "dim")
            return
        for scope, label in (("user", "用户记忆"), ("project", "项目记忆")):
            idx = env.note_store.index_text(scope) or "（空）"
            host.show(f"── {label}索引 ──\n{idx}", "dim")

    async def permission(host: CommandHost, args: str) -> None:
        if env.permission is None:
            host.show("权限引擎未启用", "warn")
            return
        if not args:
            host.show(f"当前权限模式: {env.permission.mode}", "dim")
            return
        if args in _MODES:
            env.permission.mode = args
            host.refresh_toolbar()
            host.show(f"权限模式已切换为 {args}", "dim")
        else:
            host.show("用法: /permission strict|default|permissive", "warn")

    async def status(host: CommandHost, args: str) -> None:
        info = host.status_info()
        est = env.compactor.estimator.estimate(env.conv.messages)
        ledger = len(env.compactor.offloader.state.seen_ids)
        lines = [
            f"协议/模型: {env.config.protocol} · {env.config.model}",
            f"会话存档: {info.get('session_id') or '未启用'}",
            f"消息数: {len(env.conv.messages)}",
            f"token 估算: ~{est:,} / {env.config.context_window:,}",
            f"压缩账本: {ledger} 项已冻结",
            f"权限模式: {env.permission.mode if env.permission else '?'}",
        ]
        host.show("\n".join(lines))

    async def skills(host: CommandHost, args: str) -> None:
        mgr = env.skill_manager
        if mgr is None:
            host.show("Skill 功能未启用", "warn")
            return
        active = mgr.active_names()
        lines = [
            f"{'*' if s.name in active else ' '} /{s.name}"
            f"  [{s.layer}] {s.desc}（{s.mode}）"
            for s in sorted(mgr.index.values(), key=lambda x: x.name)
        ]
        host.show(
            "可用 Skills（* = 已激活）：\n" + ("\n".join(lines) or "（无）")
        )

    async def tasks(host: CommandHost, args: str) -> None:
        mgr = env.task_manager
        if mgr is None:
            host.show("后台任务功能未启用", "warn")
            return
        if args:
            info = mgr.get(args.strip())
            if info is None:
                host.show(f"找不到任务 {args}", "warn")
                return
            host.show(
                f"{info.id} [{info.status}] {info.name}\n"
                f"{info.result or info.error or '（尚无结果）'}"
            )
            return
        rows = mgr.list()
        if not rows:
            host.show("没有后台任务", "dim")
            return
        lines = [
            f"{t.id}  {t.status:<10}  {t.name}  {t.title}"
            for t in rows
        ]
        host.show("后台任务（/tasks N 看详情）：\n" + "\n".join(lines))

    async def review(host: CommandHost, args: str) -> None:
        target = args or "当前工作区未提交的改动（用 git diff/status 查看）"
        await host.send_prompt(
            f"请审查{target}，关注正确性、边界情况、可读性，"
            "按严重程度列出问题。"
        )

    def find_turn(ident: str):
        current = env.tool_ctx.turn if env.tool_ctx else None
        turns = env.session_store.turns() if env.session_store else []
        if current is not None and all(turn.id != current.id for turn in turns):
            turns.append(current)
        if ident:
            return next((turn for turn in turns if turn.id == ident), None)
        return next((turn for turn in reversed(turns) if turn.changes or turn.verification), None)

    async def changes(host: CommandHost, args: str) -> None:
        turn = find_turn(args.strip())
        if turn is None:
            host.show("没有可查看的轮次记录", "warn")
            return
        host.show("\n".join(filter(None, (
            f"轮次 {turn.id}" + (" · 已撤销" if turn.undone else ""),
            turn.diff(), turn.plan_text(), turn.summary(),
        ))))

    async def undo(host: CommandHost, args: str) -> None:
        fields = args.split()
        if len(fields) != 2 or fields[1] != "confirm":
            host.show("先用 /changes 查看差异，再用 /undo <轮次> confirm 确认撤销", "warn")
            return
        if env.tool_ctx is None or env.tool_ctx.allow_read_only:
            host.show("当前模式不能撤销文件改动", "warn")
            return
        turn = find_turn(fields[0])
        if turn is None or not turn.changes:
            host.show("找不到可撤销的改动", "warn")
            return
        try:
            count = turn.undo(env.tool_ctx.cwd)
            if env.session_store is not None:
                env.session_store.save_turn(turn)
            if env.tool_ctx.turn and env.tool_ctx.turn.id == turn.id:
                env.tool_ctx.turn = turn
        except (OSError, ValueError) as error:
            host.show(f"撤销中止：{error}", "warn")
            return
        host.show(f"已还原 {count} 个文件")

    async def exit_(host: CommandHost, args: str) -> None:
        host.quit()

    reg.register(Command(
        name="help", handler=help_, kind="local",
        desc="显示本帮助",
    ))
    reg.register(Command(
        name="compact", handler=compact, kind="local",
        desc="手动压缩上下文（工具结果存盘 + 摘要）",
    ))
    reg.register(Command(
        name="clear", handler=clear, kind="ui",
        desc="清空对话历史（旧会话仍可 /session 恢复）",
    ))
    reg.register(Command(
        name="plan", handler=plan, kind="ui",
        desc="进入计划模式（只读工具，先出方案）",
    ))
    reg.register(Command(
        name="do", handler=do, kind="ui",
        desc="退出计划模式，恢复全部工具",
    ))
    reg.register(Command(
        name="session", handler=session, kind="local",
        desc="会话存档列表 / 恢复历史会话",
        usage="/session [N|id前缀]", aliases=("resume",),
        arg_hint="N 或 id 前缀",
    ))
    reg.register(Command(
        name="learn", handler=learn, kind="local",
        desc="查看、评价、回滚或清除自适应经验",
        usage="/learn [show|good|bad|rollback 技能名|forget]",
    ))
    reg.register(Command(
        name="memory", handler=memory, kind="local",
        desc="查看当前记忆索引",
    ))
    reg.register(Command(
        name="permission", handler=permission, kind="ui",
        desc="查看或切换权限模式（strict | default | permissive）",
        usage="/permission [模式]", aliases=("mode",),
        arg_hint="strict|default|permissive",
    ))
    reg.register(Command(
        name="skills", handler=skills, kind="local",
        desc="列出可用 Skills 及激活状态",
    ))
    reg.register(Command(
        name="status", handler=status, kind="local",
        desc="查看模型 / 会话 / token 估算等状态",
    ))
    reg.register(Command(
        name="tasks", handler=tasks, kind="local",
        desc="查看后台子 Agent 任务列表 / 结果",
        usage="/tasks [id]", arg_hint="任务 id",
    ))
    reg.register(Command(
        name="changes", handler=changes, kind="local",
        desc="查看最近一轮或指定轮次的差异与验证", usage="/changes [轮次]",
    ))
    reg.register(Command(
        name="undo", handler=undo, kind="local",
        desc="撤销指定轮次记录的文件编辑", usage="/undo <轮次> confirm",
    ))
    reg.register(Command(
        name="review", handler=review, kind="prompt",
        desc="对改动或指定目标做一次代码审查",
        usage="/review [目标]", arg_hint="审查目标（默认未提交改动）",
    ))
    reg.register(Command(
        name="exit", handler=exit_, kind="local",
        desc="退出 MewCode", aliases=("quit",),
    ))
