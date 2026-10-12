# MewCode · Phase 9 实施计划（Plan）

> 依 [spec.md](spec.md)。新增 `src/mewcode/commands/`；app.py 输入循环换成分发器。

## 架构

```
commands/
├── base.py       # Command / CommandHost(Protocol) / CommandEnv / CommandConflictError
├── registry.py   # CommandRegistry（注册+冲突+查表+补全）+ parse + dispatch
└── builtins.py   # register_builtins(registry, env) —— 11 条内置命令
```

```
cli.py → run_repl
            │ 启动：registry = CommandRegistry(); register_builtins(reg, env)
            │       conflicts → CommandConflictError → stderr + exit 2
            │ 循环：text → dispatch(text, host, env, reg)
            │          ├─ True  → 本地执行
            │          └─ False → ask(text) → AgentLoop
            │ 补全：CommandCompleter → PromptSession(completer=)
```

## 实施步骤

### T1 基础层（base + registry + parse）

- `Command` dataclass、`CommandType` literal、`CommandHost` Protocol、`CommandEnv` dataclass、`CommandConflictError`
- `parse(text) -> (name, args) | None`
- `CommandRegistry`：`__init__` 拍平查重、`lookup`、`complete`、`help_lines`、`dispatch(text, host, env)` async
- 全部纯逻辑可无头测试

### T2 内置命令（builtins）

- 11 条 handler 迁移/新写；每条 `(host, args)` 签名
- 从 app.py 现有 if/elif 链搬实现，参数化到 env/host
- `/review` prompt 拼装

### T3 接线（app.py）

- `ReplHost`：实现 `CommandHost`，内部封装 emit_line/session/permission/退出标志
- 输入循环 if/elif → `await dispatch`
- `PromptSession(completer=CommandCompleter(reg))`
- toolbar 加常驻 `[PLAN]`/`[DEFAULT]` 标记
- `/quit`、`/mode`、`/resume` 由别名承接

### T4 测试 + 验收

- registry：冲突抛出、大小写、补全、help
- parse：边界（空、/、多空格、大小写）
- dispatch：命中/未命中/异常吞掉
- builtins：Mock host + 真 env 逐条验证副作用（conv/permission/plan 状态）
- 手动 smoke：补全菜单、/status、/review、模式标记

## 风险与对策

| 风险 | 对策 |
|---|---|
| host/env 接口漏需求 | 先列全 11 条命令所需方法再写 Protocol |
| /review 无限递归（提示词里又调 /review?） | prompt 走 ask() 通道是普通文本，不进 dispatch——天然无递归 |
| 别名与既有输入习惯冲突 | `mode`/`resume`/`quit` 保留为别名，不删旧习惯 |
