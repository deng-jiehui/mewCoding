# MewCode · Phase 12 任务清单（Task）

> 按 [plan.md](plan.md) 拆解。每任务：写测试 → 实现 → 跑验证 → 提交。

## T1 角色模型 + align_seed 上提

**文件**：`subagent/model.py`、`conversation.py`、`skills/manager.py`、`tests/test_subagent_role.py`

- `AgentRole(name, desc, tools, disallowed, model, permission_mode, max_turns, system_prompt, body, layer)`
- `scan(dirs) -> (roles, warnings)`：四层覆盖；缺 name/desc 跳过+warning；
  model/permissionMode 非法 → warning + fallback（inherit/default）（AC22）
- `permission_mode="dontAsk"` → 映射 `permissive`
- `align_seed` 上提 `conversation.py` 公开函数，skills/manager 改 import

**测试要点**：

```python
# 四层覆盖顺序 project>user>builtin>plugin
# 坏文件跳过；unknown model/mode → warning + fallback 默认（AC22）
# dontAsk → permissive 映射
# align_seed：tool_result 首条对齐、纯文本首条不扩
```

**验证**：`pytest tests/test_subagent_role.py` + skills 既有测试绿。

---

## T2 runner（两种形态 + 隔离装配）

**文件**：`subagent/runner.py`、`tools/base.py`、`tests/test_subagent_runner.py`

- `RunnerDeps` dataclass：provider/factory、hooks、rules、permission_ask、emit、cwd、config、parent_ctx/conv
- `SubAgentHandle(conv, ctx, deps, role)`：可复活
- `launch_role(role, prompt, deps) -> handle`：空 conv + systemPrompt/body module +
  allowed = 全集 − ROLE_DENY ∩ tools − disallowed
- `launch_fork(prompt, parent, deps) -> handle`：boilerplate 首条 + 对齐种子 +
  父 system 装配 + allowed = 父 − {skill}（agent 保留）
- `run_once(handle) -> (text, usage, tool_count)`：跑 loop 归集事件；异常隔离 → failed
- ctx 新字段：`subagent_kind`、`detach_event`、`fork_marker`

**测试要点**：

```python
# role 路径：终复文本返回；agent 不在 specs；tools 白名单收窄
# fork 路径：首条 user <fork_boilerplate> 起头；种子前缀与父一致（AC4）；
#   agent 在 specs 但 ctx.subagent_kind=="fork"
# model=haiku → factory 被调；inherit → 复用
# permissionMode=dontAsk → 子 engine permissive（AC7）；default → permission_ask 带 [来自 SubAgent] 前缀
# 异常 → failed 不抛主流程（AC20）
```

**验证**：`pytest tests/test_subagent_runner.py` 全绿。

---

## T3 后台管理器 + 五件工具

**文件**：`subagent/manager.py`、`subagent/tool.py`、`tests/test_subagent_tool.py`

- `TaskInfo`（含 handle/name/tool_count）+ `spawn/list/get/stop/notices/cancel_all`
- `AgentTool`：subagent_type 分流、未知 type 结构化错误（AC3）、
  fork 强制后台、`enable_subagent_background=false` 报错（AC18）、
  前台 wait_for(120) 超时转后台（AC10）、detach_event 转后台（AC11）、
  `subagent_kind=="fork"` 拦截（AC5）、boilerplate 兜底（AC19）
- `task_list/task_get/task_stop`（AC13/14）
- `send_message`：done handle 复活重跑 → 新 notification（AC15）；cancelled → 错误
- 完成回调：status/result/usage/tool_count 落表 + `<task-notification>` 入队（AC12）

**测试要点**：

```python
# AC2/3/5/9/10/11/12/13/14/15/18/19 逐条用例
# async_launched 立即返回不阻塞
# send_message 复活后 result 更新 + notices 再入队
```

**验证**：`pytest tests/test_subagent_tool.py` 全绿。

---

## T4 接线 + Skill 重构 + Hook 兑现

**文件**：`config.py`、`app.py`、`commands/builtins.py`、`hooks/engine.py`、
`skills/manager.py`、`subagent/builtin/explore.md`、`tests/test_subagent_wiring.py`

- `config.enable_subagent_background: bool = True`
- `_KeyWatcher`：ESC + `subagent_active` 置位 → detach_event 而非取消（AC11）
- `app.py`：四层扫描 → manager → 五工具注册；NoticeReminder 入 ChainReminder；
  ctx.detach_event/subagent_active 装配；session_end `cancel_all()`
- `/tasks`、`/tasks N` 命令
- `HookEngine(agent_runner)`：agent 动作 → spawn(launch_fork, kind="hook")
- `skills/manager._run` fork 分支 → `launch_fork`（AC17）
- `builtin/explore.md` 样板

**测试要点**：

```python
# /tasks 列表/详情输出
# NoticeReminder 注入/清空
# hook agent 动作 → spawn 被调
# skill fork 走底座（mock launch_fork 验证调用路径）
# 无 agents 目录正常启动
```

**验证**：`pytest` 全量绿 + 手动 smoke。

---

## T5 端到端验收

- checklist 逐项过（对应 AC1–AC22）

---

## 进度追踪

| 任务 | 状态 |
|------|------|
| T1 模型 + align_seed | ✅ `7a38767` |
| T2 runner | ✅ `c5d79f9` |
| T3 管理器 + 五工具 | ✅ `fb6ebca` |
| T4 接线 + 重构 | ✅ 本次提交 |
| T5 端到端验收 | ☐ 待手动验收 |
