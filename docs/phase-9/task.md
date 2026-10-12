# MewCode · Phase 9 任务清单（Task）

> 按 [plan.md](plan.md) 拆解。每任务：写测试 → 实现 → 跑验证 → 提交。

## T1 基础层（base + registry + parse）

**文件**：`commands/base.py`、`commands/registry.py`、`commands/__init__.py`、`tests/test_commands.py`

- `Command` / `CommandHost(Protocol)` / `CommandEnv` / `CommandConflictError`
- `parse(text)`：`^/` → (name lower, args)；空/`/` 单独 → None
- `CommandRegistry`：构造拍平查重（撞名 `raise`）、`lookup`、`complete`（非隐藏）、`help_lines`
- `dispatch(text, host, env)` async：解析 → lookup → handler；未命中 warn 行；handler 异常 catch

**测试要点**：

```python
# parse："/A b c" → ("a","b c")；"/" → None；"" → None；"x" → None
# 注册：name+alias 撞名 → CommandConflictError；不撞正常
# lookup："/HELP"、"Help" 均命中 help
# complete："/he" → ["/help"]；隐藏命令不出候选
# dispatch：未命中 → host.show(warn) 且不进 handler
# handler 抛异常 → show 错误行，dispatch 返回 True
```

**验证**：`pytest tests/test_commands.py` 全绿。

---

## T2 内置命令（builtins）

**文件**：`commands/builtins.py`、`tests/test_builtins.py`

- `register_builtins(registry, env)` 注册 11 条
- handler 从 app.py if/elif 搬迁，参数化 env/host；新增 /status、/review
- /permission 校验合法值；/session 无参列表 + N/前缀加载
- /review 无参 = 未提交改动预设词；有参 = 拼目标

**测试要点**：

```python
# Mock host 记录 show/send_prompt/set_plan/quit 调用
# /help → show 文本含全部非隐藏命令名
# /plan → set_plan(True)；/do → set_plan(False)
# /permission bad → show 用法提示不切；/permission strict → mode 变更
# /status → 输出含 model/会话 id/消息数
# /session N → conv 被替换 + 新 session id
# /review → host.send_prompt 收到含"审查"的提示词；带 args → 拼进文本
# /clear → conv 空 + session_store.new_session 被调
# /compact → compactor.before_request(manual=True) 被调
# /exit → host.quit() 被调
```

**验证**：`pytest tests/test_builtins.py` 全绿。

---

## T3 接线（app.py）

**文件**：`app.py`、`commands/__init__.py` 导出

- `ReplHost` 实现 `CommandHost`（emit_line/ask 通道/set_plan/退出标志/工具栏刷新）
- 输入循环 if/elif → `await dispatch(text, host, env, registry)`
- `PromptSession(completer=CommandCompleter(registry))`
- toolbar：`[PLAN]`/`[DEFAULT]` 常驻 + 权限模式
- cli.py：CommandConflictError → stderr + exit 2

**测试要点**：

```python
# dispatch 分流：非 / 输入进 ask（不进 dispatch）
# ReplHost.send_prompt → 复用 ask() 路径（含权限/压缩/存档）
```

**验证**：`pytest` 全量绿 + 手动 smoke。

---

## T4 端到端验收

- checklist 逐项过；重点：Tab 补全菜单、`/status` 信息齐、`/review` 进对话、状态栏模式标记、`/session` 恢复

---

## 进度追踪

| 任务 | 状态 |
|------|------|
| T1 基础层 | ✅ `954a3f4` |
| T2 内置命令 | ✅ `8a3756d` |
| T3 接线 | ✅ `0148a84` |
| T4 端到端验收 | ☐ 待手动验收 |
