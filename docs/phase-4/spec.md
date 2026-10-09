# MewCode · Phase 4 需求规格（Spec）—— 结构化系统提示与 Prompt Caching

## 1. 背景与目标

Phase 1–3 让 MewCode 能自主干活，但全局指令只有三行：`SYSTEM_PROMPT` 一段静态文本，既不区分稳定/动态内容，也无法利用 API 的 prompt caching——每轮请求都把全部指令重新计费、重新编码。

本阶段目标：把全局指令拆成结构化模块，稳定部分走缓存通道（省钱省时），动态信息走消息通道注入，通过双重强化提高模型对关键规则的遵守率。

## 2. 范围

**做**：

- 七个固定模块按优先级拼装系统提示，可选模块插槽预留
- anthropic 协议下 `cache_control` 断点：工具描述 + 稳定系统模块进缓存
- system-reminder 消息：运行中注入补充指令，不污染缓存、不被当成用户输入
- 会话级开关（Plan Mode）的指令改走 reminder 通道，按轮次调度注入
- 工具 description 与全局指令双重强化关键规则
- usage 透出缓存命中字段，提供人工对比场景做定性验证

**不做**：项目指令文件（如 CLAUDE.md/AGENTS.md）加载、自动记忆、真实 MCP 接入、自动化评估、Skill 系统本体。

## 3. 功能需求

### FR-1 模块化系统提示

系统提示由 `list[SystemBlock]` 构成，按优先级从前往后拼接，模块间空行分隔：

| 顺序 | 模块 | 内容 | 缓存 |
|------|------|------|------|
| 1 | 身份 | "你是 MewCode，一个命令行 AI 编程助手……" | ✅ |
| 2 | 系统约束 | 安全边界：不泄漏密钥、不执行恶意代码、操作前评估风险 | ✅ |
| 3 | 任务模式 | 自主完成任务的方式：先探索再动手、遇歧义先问、说明计划 | ✅ |
| 4 | 动作执行 | 最小步骤原则、执行前确认依赖、失败后调整而非重复 | ✅ |
| 5 | 工具使用 | 规则强化：优先专用工具优于 run_command；edit_file 前必先 read_file；不确定路径先 find_files | ✅ |
| 6 | 语气风格 | 简洁、中文、客观、不奉承 | ✅ |
| 7 | 文本输出 | 输出格式：Markdown、代码块带语言标注、引用文件带路径行号 | ✅ |
| 8 | 环境信息 | cwd、OS、Python 版本、日期、protocol·model | ❌ |

可选模块插槽（排在环境信息**之后**，本阶段仅"自定义指令"接通）：

- 自定义指令：来自 `config.system_prompt`
- 已激活 Skill：占位接口，后续章节接入
- 长期记忆：占位接口，后续章节接入

### FR-2 缓存通道（anthropic）

- `stream()` 的 `system` 参数升级为 `str | list[SystemBlock]`；`SystemBlock = (text, cache: bool)`
- anthropic 序列化：`cache=True` 的块附加 `{cache_control: {type: "ephemeral"}}`；实际只需在**稳定模块的最后一个块**和**工具列表的最后一个 spec** 上设断点（前缀缓存语义：断点之前所有内容被缓存）
- openai 序列化：把 blocks 文本空行拼接为单个 system 消息；不提供缓存控制（各家自动 prefix 缓存，前缀稳定本身即利于命中）
- `config.cache_prompt: bool = true`：false 时 anthropic 不打任何断点（调试/对比用）

### FR-3 system-reminder 消息

- 新 ContentBlock `ReminderBlock(text)`，序列化为 user 消息内容中的 `<system-reminder>\n{text}\n</system-reminder>` 文本块
- 注入方式：AgentLoop 在每轮 stream 前，把 reminder **追加进最后一条 user 消息的 content 尾部**（不产生新消息、不产生连续同角色消息、不进缓存——消息通道本来不缓存）
- `系统约束`模块中声明语义：`<system-reminder>` 包裹的是系统补充指令，不是用户输入；遵守其内容但不要就其本身展开回复

### FR-4 Plan Mode 改走 reminder 通道

- 撤销 app 中 `_PLAN_SUFFIX` 拼进 system 的做法
- `/plan` 进入计划模式后，每轮由 `PlanModeReminder` 注入：

| 轮次（进入模式起算） | 注入内容 |
|---|---|
| 第 1 轮 | 完整指令：只读约束 + 输出分步计划要求 |
| 每满 `REMINDER_FULL_EVERY`（=5）轮 | 完整指令重发（防遗忘） |
| 其余轮 | 精简一行：`PLAN MODE 生效中：仅只读工具，输出计划不执行` |

- `/do` 退出后不再注入

### FR-5 双重强化

- 模块 5（工具使用）承载全局规则
- 六个工具的 `description` 同步强化对应条目：
  - `read_file`：读代码文件优先用它而非 run_command cat
  - `edit_file`：调用前必须先 read_file 过该文件
  - `run_command`：仅用于构建/测试/无法由专用工具完成的操作
  - `find_files`：找文件优先用它而非 run_command ls/dir/find
  - `search_code`：搜代码内容优先用它而非 run_command grep/findstr

### FR-6 缓存命中可见性

- Provider 层把 usage 归一化为统一键：`input_tokens` / `output_tokens` / `cache_read_input_tokens` / `cache_creation_input_tokens`
  - anthropic：原生字段同名，直传
  - openai：`prompt_tokens`→`input_tokens`、`completion_tokens`→`output_tokens`、`prompt_tokens_details.cached_tokens`→`cache_read_input_tokens`（openai 自动缓存只有读命中，无写字段）
- TUI 每轮结束输出一行 dim 用量：`· in 1.2k · out 340 · cache_read 8.7k`（字段缺失则省略该项）

### FR-7 兼容性

- `stream(system=str)` 旧调用不破：str 自动包装为单个 SystemBlock(cache=False)
- `config.system_prompt` 语义变化：由"整体替换"变为"追加为自定义指令模块"（**breaking change**，文档与 changelog 说明）
- 空 `tools` 列表时 anthropic 不打工具断点；`cache_prompt=false` 时不打任何断点

## 4. 非功能需求

- sysprompt 层零 TUI/IO 依赖，纯文本拼装，可单测
- 所有模块文本为常量，注释中文
- 注入调度参数为命名常量（`REMINDER_FULL_EVERY = 5`），不散落魔法数字

## 5. 验收场景（人工对比用）

| 场景 | 观察点 |
|------|--------|
| S1 同一会话第二轮起 | `cache_read` > 0 且 `in` 显著下降（缓存生效） |
| S2 `cache_prompt: false` | 无 cache_read，`in` 每轮全量（对照组） |
| S3 "把 readme 里 xxx 改掉" | 模型先 read_file 再 edit_file（规则遵守） |
| S4 `/plan` 后让它写文件 | 拒绝 + 计划输出；多轮后仍能记住约束（reminder 重发有效） |
| S5 长会话追问细节 | env/历史正常，行为无退化 |

## 6. 关键决策记录

| 决策 | 结论 | 理由 |
|------|------|------|
| 断点数量 | 2 个：工具列表末尾 + 稳定模块末尾 | anthropic 上限 4 个，够用即可，留余量给后续章节 |
| env 放 system 而非首条 user 消息 | system 末尾独立块 | 语义更准确；缓存放前缀天然隔离动态块 |
| reminder 拼进末条 user 消息 | 不新增消息 | 避免连续同角色消息与历史膨胀 |
| plan 指令移出 system | 走 reminder 按轮注入 | system 是稳定前缀，模式开关是动态的 |
| openai 不做显式缓存 | 仅保证前缀稳定 + 归一化 `cached_tokens` | 协议无 cache_control；但自动缓存命中字段可观测、可验证 |
