# MewCode · Phase 12 规格说明（Spec）——SubAgent 系统

> 目标：主 Agent 把子任务委派给独立子 Agent——干净上下文、受限工具集、独立权限追踪。
> 定义式按预定义角色执行；Fork 式继承父历史借 prompt cache 降本；结果异步回流，根治上下文污染。

## 范围

**做**：统一 `agent` 工具（subagent_type 分流）、Markdown+frontmatter 角色定义（四层加载）、
定义式/Fork 两种形态、隔离+共享边界、跑到底非交互、后台管理器（显式/超时/ESC 三种进入）、
`task_list/task_get/task_stop/send_message` 模型可见工具、`/tasks` 命令、
Skill fork 重构走公共底座、Phase 11 agent 动作兑现、`enable_subagent_background` 开关。

**不做**：Worktree 文件隔离、多 Agent 团队编排、后台任务跨会话持久化。

## 功能需求

### FR-1 角色定义文件

- 位置（低→高，同名后者覆盖）：
  `builtin/`（包内） < `plugin/`（保留层，空目录） < `~/.mewcode/agents/` < `./.mewcode/agents/`
- 格式：`name.md` = YAML frontmatter + Markdown 正文
- frontmatter（camelCase，CC 对齐）：

```yaml
---
name: explore                      # 必填，唯一
description: 只读探索代码库         # 必填，一句话
tools: [read_file, find_files]     # 可选，白名单；缺省 = 不收窄
disallowedTools: [run_command]     # 可选，黑名单，从生效集剔除
model: inherit                     # inherit|haiku|sonnet|opus|<具体名>
permissionMode: default            # default|strict|permissive|dontAsk
maxTurns: 20                       # 可选，缺省复用 config
systemPrompt: "..."                # 可选，覆盖正文作为系统提示
---
正文 Markdown = 默认系统提示（systemPrompt 字段优先）
```

- **校验**（加载期，AC22）：
  - 缺 name/description/非 dict → 跳过 + warning
  - `model` 未知值 → warning + fallback `inherit`
  - `permissionMode` 未知值 → warning + fallback `default`
  - `dontAsk` 映射引擎 `permissive`（Ask 类工具自动放行）

### FR-2 统一 `agent` 工具

```
agent(
    prompt: str,                       # 必填，任务描述
    subagent_type: str | None = None,  # 给出=定义式；缺省=Fork 式
    run_in_background: bool = False,   # 显式后台
    timeout: int = 120,                # 前台等待上限（秒），超时自动转后台
)
```

- `is_system_tool=True`，主 Agent 工具列表 schema 恒定（AC1）
- `subagent_type` 给出但不存在 → is_error「未知 subagent_type」+ 可用列表（AC3）
- Fork 路径（subagent_type 缺省）**强制后台**
- `enable_subagent_background: false` 时：fork 调用 / run_in_background:true →
  结构化错误「后台执行被禁用」（AC18）

### FR-3 两种执行形态

**定义式**：
- 空白 `Conversation`
- system = `build_system(config)` + `PromptModule("agent:{name}", systemPrompt|body, cache=False)`
- 工具列表 = `registry − ROLE_DENY ∩ tools − disallowedTools`
  （`ROLE_DENY = {"agent","skill"}`——定义式看不到 agent 工具，AC6）

**Fork 式**：
- 首条 user 以 `<fork_boilerplate>` 起头（AC4），其后接 prompt；种子 = 父历史边界对齐截取
  （`_align_seed` 上提 `conversation.align_seed`，skills 复用）
- system = 父 agent 同路径装配 → 前缀命中 prompt cache
- 工具列表 = 父 allowed − `{skill}`——**保留 `agent` 工具在列表中**（AC5，F22 设计）

### FR-4 嵌套拦截（双防线）

- `ctx.subagent_kind: str|None`（"role"|"fork"，主 agent 为 None）
- 定义式：agent 工具直接从 allowed 剔除（第一道）
- Fork：agent 工具在列表中，但 run() 检查 `ctx.subagent_kind == "fork"` →
  is_error「Fork 子 Agent 不能再启动 Agent」（AC5）
- 兜底（AC19）：fork 种子首条含 `<fork_boilerplate>`——即便 ctx 标记丢失，
  agent 工具检测到 boilerplate 存在（ctx 携带 `fork_marker` 布尔）同样拦截

### FR-5 隔离与共享

| 隔离 | 共享 |
|---|---|
| Conversation | provider（model≠inherit 才 replace(config) 另建） |
| PermissionEngine（mode 按角色，dontAsk→permissive）——**共享 rules 对象** | HookEngine |
| ToolContext（allowed/subagent_kind/fork_marker） | cwd、provider_factory |
| usage / tool_count 计数 | emit_line、permission_ask 主通道 |

- `permissionMode ≠ dontAsk` 且命中 ask 路径 → 复用主 permission_ask（串行锁），
  弹窗前 emit `[来自 SubAgent {name}] 等待审批`（AC8）
- dontAsk → 子 PermissionEngine mode=permissive，Ask 类直接放行（AC7）

### FR-6 执行、超时与后台

- 标准 `AgentLoop` 跑到底，**终复 = 最后一条 assistant 文本**（AC2）+ usage 行
- **前台**：`wait_for(task, timeout=120)`
  - 完成 → tool_result(text+usage)
  - 超时 → 自动转后台，返回 `status:"timed_out_to_background"` + task_id（AC10）
  - **ESC** → 转后台（AC11）：`_KeyWatcher` ESC 时若 `subagent_active` 置位 →
    `detach_event.set()` 不取消主 task；否则维持原取消语义
- **后台**：`run_in_background:true` → 立即返回 `{task_id, status:"async_launched"}`（AC9）
- 完成 → `manager.notices.append(...)` → `NoticeReminder` 下轮请求注入
  `<task-notification>` 块（含 task_id/status/result 摘要，AC12）
- 子 agent 异常/panic → status=failed + notification 含错误描述，主程序不崩（AC20）

### FR-7 后台任务管理器 + 四个模型可见工具

```python
@dataclass
class SubAgentHandle:      # 可复活句柄
    conv: Conversation
    ctx: ToolContext
    deps: RunnerDeps
    role: AgentRole | None

@dataclass
class TaskInfo:
    id: str            # "t1"…
    name: str          # role 名 或 "fork"
    kind: str          # role|fork|hook|skill
    status: str        # running|done|failed|cancelled
    handle: SubAgentHandle | None   # send_message 复活用
    result: str | None
    usage: dict        # {"input":n,"output":n}
    tool_count: int
    task: asyncio.Task | None
    started/finished: float
```

- `task_list` → 列表 `{id,name,status,tool_count}`（AC13）
- `task_get(task_id)` → result（AC14）
- `task_stop(task_id)` → cancel，status=cancelled（AC14）
- `send_message(name, message)` → 匹配存活 handle（done 状态可复活）：
  append user message → 重新跑 loop → 结果作新 `<task-notification>` 注入（AC15）
- 四个工具均为 `is_system_tool`，主 Agent 可见；子 agent 同受 allowed 过滤

### FR-8 `/tasks` 命令

`/tasks` 列表、`/tasks N` 结果全文（CommandEnv 加 task_manager，kind=ui）

### FR-9 Skill fork 重构（AC17）

`skills/manager._run` fork 分支改调 `subagent.runner.launch_fork(...)`（公共函数）：
装饰参数（SOP 模块 + history 对齐种子 + 禁 skill 工具）后走同一底座。

### FR-10 Hook 兑现

`HookEngine(agent_runner)`：agent 动作 → `manager.spawn(launch_fork(prompt,...), kind="hook")`

### FR-11 配置

```yaml
enable_subagent_background: true    # false → fork/run_in_background 报错（AC18）
```

### FR-12 内置样板

`builtin/explore.md`：`tools:[read_file,find_files,search_code]`、`permissionMode: dontAsk`、`maxTurns:15`

## 边界场景

| 场景 | 行为 |
|---|---|
| role 不存在 | is_error「未知 subagent_type」+ 列表（AC3） |
| fork 时父 conv 空 | boilerplate+prompt 直接启动 |
| ESC 无前台 subagent | 维持取消主 task 原语义 |
| 后台完成时主 agent 空闲 | notices 留队列，下次请求注入 |
| send_message 到已 cancelled | is_error「任务已终止」 |
| enable_subagent_background=false + fork | 结构化错误（AC18） |

## 依赖

无新增第三方依赖。

## 验收标准映射（AC1–AC22）

| AC | 对应条目 |
|---|---|
| AC1 工具注册/schema/定义式不可见 | FR-2、FR-3 ROLE_DENY |
| AC2 终复文本回流 | FR-6 |
| AC3 未知 type 结构化错误 | FR-2 |
| AC4 fork boilerplate+前缀一致 | FR-3 |
| AC5 fork 列表有 agent 但拦截 | FR-4 |
| AC6 定义式剔除 agent | FR-3 ROLE_DENY |
| AC7 dontAsk 放行 | FR-1/FR-5 |
| AC8 弹窗 [来自 SubAgent X] | FR-5 |
| AC9 async_launched | FR-6 |
| AC10 120s 超时转后台 | FR-6 |
| AC11 ESC 转后台 | FR-6 |
| AC12 task-notification | FR-6 |
| AC13/14 task_list/get/stop | FR-7 |
| AC15 send_message 复活 | FR-7 SubAgentHandle |
| AC16 四层覆盖 | FR-1 |
| AC17 skill fork 走底座 | FR-9 |
| AC18 开关禁用 | FR-2/FR-11 |
| AC19 boilerplate 兜底 | FR-4 |
| AC20 panic 隔离 | FR-6 |
| AC21 自定义角色字段全生效 | FR-1/FR-3/FR-5 |
| AC22 非法字段 fallback | FR-1 校验 |
