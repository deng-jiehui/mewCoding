# MewCode · Phase 12 规格说明（Spec）——SubAgent 系统

> 目标：主 Agent 把子任务委派给独立子 Agent——干净上下文、受限工具集、独立权限追踪。
> 定义式按预定义角色执行；Fork 式继承父历史借 prompt cache 降本；结果异步回流，根治上下文污染。

## 范围

**做**：统一 `agent` 工具（type 分流 role|fork）、Markdown+frontmatter 角色定义（四层加载）、
两种执行形态、运行时隔离+基础设施共享、跑到底非交互执行、后台任务管理器（三种进入方式）、
多层工具过滤防嵌套、`/tasks` 命令、Phase 11 agent 动作占位兑现。

**不做**：Worktree 文件隔离、多 Agent 团队编排、后台任务跨会话持久化。

## 功能需求

### FR-1 角色定义文件

- 位置（低→高优先级，同名后者覆盖）：
  `builtin/`（包内） < `plugin/`（保留层，本期空目录） < `~/.mewcode/agents/` < `./.mewcode/agents/`
- 格式：`name.md` = YAML frontmatter + Markdown 正文（正文 = 子 Agent 系统提示）
- frontmatter 字段：

```yaml
---
name: explore                    # 必填，唯一；与命令撞名不管（不注册斜杠）
description: 代码库只读探索        # 必填，一句话
tools: [read_file, find_files]   # 可选，白名单；缺省 = 不收窄
deny_tools: [run_command]        # 可选，黑名单，从生效集剔除
model: inherit                   # 可选：inherit|haiku|sonnet|opus|<具体模型名>
max_iterations: 20               # 可选，缺省复用 config
permission_mode: default         # 可选：default|strict|permissive，缺省 default
---
你是代码库探索专家……（正文 = 子 Agent 的系统提示，全程伴随）
```

- 集中校验于加载期：坏文件（无 name/desc、字段非法）跳过 + warning，不阻断其余

### FR-2 统一 `agent` 工具

```
agent(
    type: "role" | "fork",     # 必填，分流
    role: str = "",            # type=role 必填，角色名
    prompt: str,               # 必填，任务描述
    background: bool = False,  # 显式后台
    timeout: int = 240,        # 前台等待上限（秒），超时自动转后台
)
```

- `is_system_tool=True`，工具列表恒定（两条路径同一个工具）
- `type=fork` 时 `role` 忽略、`background` 强制 True
- `type=role` 时 role 不存在 → is_error 返回（附可用角色列表）

### FR-3 两种执行形态

**定义式（role）**：
- 空白 `Conversation`
- system = `build_system(config, extra)` + `PromptModule("agent:{role}", role_body, cache=False)`
- 生效工具集 = `registry 全集 − NESTED_DENY ∩ role.tools − role.deny_tools`（role 无白名单字段则不减交集项）

**Fork 式（fork）**：
- 种子 = 父 `conv.messages` 边界对齐截取（`_align_seed` 提为 `conversation.align_seed` 公共函数，skills 复用）
- system = 父 agent 同路径装配（instr + mem + skills 索引）→ 前缀命中 prompt cache
- 生效工具集 = 父 `ctx.allowed_tools − NESTED_DENY`（父 None 则全集减嵌套禁表）

**`NESTED_DENY = {"agent", "skill"}`**：子 Agent 不得再委派、不得激活 Skill——防无限嵌套。

### FR-4 隔离与共享

| 隔离（每子 Agent 新建） | 共享 |
|---|---|
| `Conversation` | provider（role.model ≠ inherit 才 `replace(config, model=...)` 另建） |
| `PermissionEngine`（mode 按角色）——**共享 rules 对象**（用户 p 批准不浪费） | HookEngine（子 agent 内 hook 照常生效） |
| `ToolContext`（allowed_tools 按 FR-3 过滤） | cwd、provider_factory、permission_ask 主通道 |
| usage 累计（UsageOut → task.usage） | emit_line（子事件输出主 TUI） |

- 子 Agent "跑到底"非交互 ≠ 无权限确认：`permission_ask` 复用主通道（串行锁已有），
  后台任务可弹确认；角色声明 `permission_mode: permissive` 才是无人值守
- 子 Agent 工具 timeout/输出截断复用 registry 现有逻辑

### FR-5 执行与结果回流

- 标准 `AgentLoop`，终复（模型不再调工具）即完成，末轮文本 = 结果
- **前台**：`asyncio.wait_for(task, timeout)` → 结果作 tool_result 返回（附 usage 行）
- **后台**：立即返回 `task tN 已启动`；完成时 `manager.notices.append(summary)` →
  `NoticeReminder` 下轮请求注入末条 user（复用 reminder 通道，不插消息——不破坏交替）
- 前台超时 → 自动转后台，返回 `已转后台 tN`
- **手动切**：`_KeyWatcher` 增加 `\x02`（Ctrl+B）→ `ctx.detach_event.set()` →
  前台等待轮询到标志即转后台返回（任务不取消）
- 子 Agent 中途失败/被取消 → task.status=failed/cancelled，notices 照样回流错误摘要

### FR-6 后台任务管理器

```python
@dataclass
class TaskInfo:
    id: str          # "t1","t2"…
    kind: str        # "role:explore" | "fork" | "hook"
    title: str       # 首行摘要（prompt 前 50 字）
    status: str      # running|done|failed|cancelled
    task: asyncio.Task
    result: str | None
    usage: dict      # {"input": n, "output": n}
    started: float
    finished: float | None
```

- `spawn(coro, kind, title) -> TaskInfo`；`list()`；`get(id)`
- 完成回调统一写 status/result/usage + notices 入队
- session 结束：残余 running 任务 cancel + 短暂 await

### FR-7 `/tasks` 命令

- `/tasks`：列表 `id 状态 耗时 标题`
- `/tasks N`：结果全文（done）或当前状态（running）
- kind=`ui`，`CommandEnv` 加 `task_manager` 字段

### FR-8 Phase 11 占位兑现

- `HookEngine` 构造加 `agent_runner: Callable[[str], Awaitable] | None`
- agent 动作 → `agent_runner(rendered_prompt)`（走 fork 后台路径）
- `None` 时维持现状只记日志

### FR-9 内置样板

`builtin/explore.md`：

```yaml
name: explore
description: 只读探索代码库，返回结构与关键位置摘要
tools: [read_file, find_files, search_code]
permission_mode: permissive        # 只读工具集，无需打扰
max_iterations: 15
```

## 非功能需求

- 子 Agent 输出走 emit_line（`[tN·role]` 前缀标识来源）
- 主 Agent 取消（Esc）不连带杀后台任务（detached 存活）
- 全部隔离件异常不传染主会话（runner 内 try/except → failed 状态）

## 边界场景

| 场景 | 行为 |
|---|---|
| role 名不存在 | is_error + 可用列表 |
| 子 Agent 超 max_iterations | AgentDone(incomplete) → 按已有逻辑回流说明 |
| 后台任务完成时主 agent 空闲 | notices 留队列，下次请求注入 |
| fork 时父 conv 为空 | 种子空 → 退化为纯 prompt 启动 |
| Ctrl+B 无前台 agent 在跑 | detach_event 置位但无人消费，下次调用前清零 |

## 依赖

无新增第三方依赖。
