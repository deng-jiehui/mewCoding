"""命令注册中心 + 解析器 + 分发器。"""

from __future__ import annotations

from mewcode.commands.base import (
    Command,
    CommandConflictError,
    CommandHost,
)


def parse(text: str) -> tuple[str, str] | None:
    """^/ 进入解析 → (name lower, args)；非命令/空/单字符 / → None。"""
    t = text.strip()
    if not t.startswith("/") or t == "/":
        return None
    head, _, tail = t[1:].partition(" ")
    name = head.lower()
    return (name, tail.strip()) if name else None


class CommandRegistry:
    def __init__(self, commands=()) -> None:
        self._by_key: dict[str, Command] = {}
        self._commands: list[Command] = []
        for c in commands:
            self.register(c)

    def register(self, cmd: Command) -> None:
        """name + aliases 拍平查重——撞名启动期立即炸。"""
        keys = [cmd.name.lower(), *(a.lower() for a in cmd.aliases)]
        for k in keys:
            if k in self._by_key:
                raise CommandConflictError(
                    f"命令名冲突: /{k}（{cmd.name} 与 "
                    f"{self._by_key[k].name} 重复注册）"
                )
        for k in keys:
            self._by_key[k] = cmd
        self._commands.append(cmd)

    def lookup(self, name: str) -> Command | None:
        return self._by_key.get(name.lower().lstrip("/"))

    def complete(self, prefix: str) -> list[str]:
        """非隐藏命令的前缀补全，返回带 / 的完整候选。"""
        p = prefix.lstrip("/").lower()
        out = {
            "/" + k
            for c in self._commands
            if not c.hidden
            for k in (c.name.lower(), *(a.lower() for a in c.aliases))
            if k.startswith(p)
        }
        return sorted(out)

    def help_lines(self) -> list[str]:
        """非隐藏命令的 help 行（usage + 别名 + 描述），按主名排序。"""
        lines = []
        for c in sorted(self._commands, key=lambda c: c.name):
            if c.hidden:
                continue
            usage = c.usage or f"/{c.name}"
            alias = f"（别名: {'、'.join(c.aliases)}）" if c.aliases else ""
            lines.append(f"  {usage}{alias}  {c.desc}")
        return lines


async def dispatch(
    text: str, host: CommandHost, registry: CommandRegistry
) -> bool:
    """入口分流：是命令 → 本地执行返回 True；不是 → False 走 AI。"""
    parsed = parse(text)
    if parsed is None:
        return False
    name, args = parsed
    cmd = registry.lookup(name)
    if cmd is None:
        host.show(f"未知命令 /{name}，输入 /help 查看可用命令", "warn")
        return True
    try:
        await cmd.handler(host, args)
    except Exception as e:  # 命令失败不炸 REPL
        host.show(f"命令 /{name} 执行失败：{e}", "error")
    return True
