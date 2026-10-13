# MewCode · Phase 12 任务清单（Task）

> 按 [plan.md](plan.md) 拆解。每任务：写测试 → 实现 → 跑验证 → 提交。

## T1 角色模型 + runner

**文件**：`subagent/model.py`、`subagent/runner.py`、`conversation.py`、`tests/test_subagent_role.py`

- `AgentRole(name, desc, tools, deny_tools, model, max_iterations, permission_mode, body, layer)`
- `scan(dirs) -> (roles, warnings)`：四层覆盖、坏文件跳过、字段校验
- `align_seed(msgs, n)` 从 skills/manager 上提到 `conversation.py`（公开），manager 改 import
- `run_role(role, prompt, deps) -> (text, usage)`：空 conv + role body module + 多层过滤 ctx
- `run_fork(prompt, parent_ctx/conv, deps) -> (text, usage)`：对齐种子 + 父 system 复用
- deps dataclass：provider/factory、hooks、rules、permission_ask、emit、cwd、config
- `NESTED_DENY = {"agent", "skill"}`

**测试要点**：

```python
# scan：四层覆盖（同名高优先胜）、坏文件跳过+warning、缺 name/desc 跳过
# run_role：fake provider 一轮终复 → text 回流；tools 白名单生效（specs 收窄）
# run_fork：种子含父历史、agent/skill 不在 allowed、NESTED_DENY 拦截验证
# model=haiku → provider_factory 被调（model 覆盖）；inherit → 复用父 provider
# permission_mode → 子 PermissionEngine mode 正确、rules 对象共享
```

**验证**：`pytest tests/test_subagent_role.py` 全绿。

---

## T2 后台管理器 + 统一工具

**文件**：`subagent/manager.py`、`subagent/tool.py`、`tests/test_subagent_tool.py`

- `TaskInfo` 表 + `spawn/list/get/notices/cancel_all`
- 完成回调：status/result/usage 落表 + notices 入队（done/failed/cancelled 都回流）
- `AgentTool`：type 分流、role 存在性校验、fork 强制后台
- 前台：`wait_for` 超时转后台；`detach_event` 轮询转后台；任务不取消
- 后台：立即返回 `task tN 已启动`
- usage 行附在结果尾

**测试要点**：

```python
# agent(type=role) 前台完成 → tool_result 含终复文本 + usage
# role 不存在 → is_error + 列表
# type=fork 强制后台 → 立即返回 tN
# timeout 极小 → 前台转后台（任务仍在跑，结果后续 notices 到）
# detach_event.set() → 前台转后台
# spawn 完成回调 → notices 队列收到摘要
```

**验证**：`pytest tests/test_subagent_tool.py` 全绿。

---

## T3 接线

**文件**：`tools/base.py`、`app.py`、`commands/builtins.py`、`hooks/engine.py`、`subagent/builtin/explore.md`、`tests/test_subagent_wiring.py`

- `ToolContext.detach_event: threading.Event`（缺省 None 兼容）
- `app.py`：四层扫描 → roles → BackgroundManager → AgentTool 注册；
  `ChainReminder` 加 `NoticeReminder(manager)`；`ctx.detach_event` 装配；
  `_KeyWatcher` 加 `\x02` → detach_event.set()；session_end `manager.cancel_all()`
- `/tasks`、`/tasks N` 命令（CommandEnv 加 task_manager）
- `HookEngine(agent_runner=...)`：app 注入 `lambda p: manager.spawn(run_fork(p,...), "hook", ...)`
- `builtin/explore.md` 样板

**测试要点**：

```python
# registry.execute 里 agent 工具可调（fake deps 全链路）
# /tasks 列表/详情输出格式
# NoticeReminder：manager.notices 有值 → 注入；空 → None
# hook agent 动作 → agent_runner 被调（mock 验证）
```

**验证**：`pytest` 全量绿 + 手动 smoke。

---

## T4 端到端验收

- checklist 逐项过；重点：后台 notices 回流、Ctrl+B 手动切、fork cache 命中、嵌套拦截

---

## 进度追踪

| 任务 | 状态 |
|------|------|
| T1 模型 + runner | ☐ |
| T2 管理器 + 工具 | ☐ |
| T3 接线 | ☐ |
| T4 端到端验收 | ☐ |
