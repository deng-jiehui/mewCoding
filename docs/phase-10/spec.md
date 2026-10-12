# MewCode · Phase 10 规格说明（Spec）——Skill 系统

> 目标：可复用 AI 操作封装成带元信息的 Markdown 文件，两阶段加载 + 双执行模式 + 工具白名单。
> 启动时 Agent 只见名字和说明，用时才加载完整指令；常用 SOP 不重复手输。

## 范围

**做**：Skill 文件格式（frontmatter + 正文 + `{{args}}` 占位）、三级目录扫描、两阶段加载、
system-reminder 位钉上下文、shared/fork 两种执行模式、工具白名单（specs 过滤 + execute 硬拦）、
斜杠命令自动注册、热更新、`/clear` 联动、`/skills` 管理命令、内置 commit/review/test 三样板、目录型 Skill（专属工具包）。

**不做**：Skill 市场分发/版本管理、Skill 间依赖声明、嵌套 fork（fork 内禁用 skill 工具）、目录型工具的流式输出。

## 功能需求

### FR-1 Skill 文件格式

单文件型 `xxx.md`（YAML frontmatter + Markdown 正文）：

```markdown
---
name: commit                # 必填，唯一名（小写 slug，即斜杠命令名）
description: 分析改动并生成提交信息   # 必填，一句话
tools: [run_command]        # 可选，工具白名单（含专属工具名）；缺省=不收窄
mode: shared                # 可选，shared|fork，缺省 shared
history: 10                 # 可选，fork 专用：带主历史末 N 条消息，缺省 0
model: gpt-4o               # 可选，fork 专用：覆盖模型
---
SOP 正文（发给模型的指令），支持 {{args}} 占位符替换用户传入参数。
```

目录型 `xxx/`：能力包，`SKILL.md` 同上 + `tools/` 子目录放专属工具——

```
foo/
├── SKILL.md
└── tools/
    ├── bar.json    # {"name","description","parameters":{JSON Schema object}}
    └── bar.py      # stdin 收 JSON 参数 → stdout 输出文本；非零退出码 = is_error
```

- 专属工具以 `bar` 为名注册进 ToolRegistry（同名覆盖内置不允许——撞名即扫描错误）
- 专属工具 subprocess 执行：`.venv` 同级解释器 `sys.executable`，超时 60s

### FR-2 三级目录扫描（`skills/loader.py`）

- 层序（高→低）：`./.mewcode/skills/` → `~/.mewcode/skills/` → 包内 `skills/builtin/`
- `scan() -> (index, errors)`：只解析 frontmatter 建索引 `{name: SkillStub}`；同名低层被高层覆盖
- 单个文件 frontmatter 坏/缺必填字段 → 跳过 + 记 errors（启动时逐条 warn 显示），不阻断整体
- **白名单启动校验**：`tools` 引用不存在于 ToolRegistry 且非自身 `tools/*.json` 推出的专属工具名 → 记 errors + 该 Skill 禁用（启动期可见，不留到运行时炸）

### FR-3 两阶段加载

- **stage1（启动）**：索引 `{name: desc}` 拼成 `# 可用 Skills` 模块进 system prompt 尾部（`skills:index`，`cache=False`——激活态/热更新要可变）
- **stage2（激活）**：`SkillManager.activate(name, args)` → 读正文 + 渲染 `{{args}}` → 目录型加载专属工具注册进 ToolRegistry → 记入 active 集
- `skill` 内置工具（`is_system_tool=True`）：`{name: str, args: str = ""}`——模型自主激活的入口

### FR-4 激活态钉上下文（system-reminder 位）

- `ChainReminder(ReminderPolicy)`：组合多个 policy，返回各非 None 文本的 `"\n\n"` 拼接
- `SkillReminder(manager)`：每轮返回全部 active skill 的**已渲染 SOP**（多条按激活序拼接），无 active → None
- `ask()`：`reminder = ChainReminder([plan_policy, skill_reminder])`——SOP 经 `_with_reminder` 拼进末条 user 尾部，`<system-reminder>` 形态
- 与 Plan Mode 的 FULL/BRIEF 节奏不同：SOP **每轮全量**重发（指令完整性优先，发的是渲染后文本不是引用）

### FR-5 执行模式

| mode | 语义 |
|---|---|
| shared | SOP 钉进当前对话，模型原地执行，全部消息留在主历史 |
| fork | 新建 Conversation（种子 = 主历史末 `history` 条**边界对齐截取** + `SOP({{args}})` 为 user 消息）→ 独立 AgentLoop → 终复文本作结果回流主历史 |

- 截取边界对齐：取末 N 条后向前扩展——若切片首条为 assistant 或 tool_result 型 user，继续前含直到首条是普通 user 文本消息（防悬空 tool_result / 首条非 user）

- fork 的 `model` 有值 → `dataclasses.replace(config, model=x)` + `provider_factory` 另建 provider
- fork 内 `allowed_tools` = 该 skill 白名单 ∪ 专属工具（**不含 skill 工具**——禁嵌套）
- fork 不带独立 compactor（复用主 compactor）不带 plan reminder

### FR-6 工具白名单

- `ToolContext` 新增 `allowed_tools: frozenset[str] | None`——每轮 `ask()` 由 `manager.allowed()` 重算赋值
- 生效集 = ⋂：所有 active skill 白名单之**并集** ∪ 各 skill 专属工具名 ∪ `{skill}`（恒在）；全 active skill 都无 `tools` 字段 → None（不收窄）
- 过滤双闸：① `specs` 列表按白名单过滤（模型只见允许的）；② `registry.execute` 硬拦白名单外调用（幻觉调用也过不去，返回 `权限拒绝`式错误行）

### FR-7 斜杠命令 + 热更新 + 联动

- 索引内每个 skill 自动注册 `/{name} [args]`（kind=prompt，desc=skill desc）：
  - shared → `activate` + `host.send_prompt(args or f"请执行 {name}")`
  - fork → `activate` + `run_fork` + `send_prompt(f"[{name} 独立执行结果]\n{summary}\n请向用户汇报要点。")`
- 热更新：`activate`/`dispatch` 时 stat 源文件 mtime，与缓存不一致 → 重走 stage2 解析
- `/clear` 联动：`manager.clear_active()`（专属工具一并从 ToolRegistry 摘除）
- `/skills` 命令：列出索引（name/desc/mode/来源层）+ 标记已激活项
- Skill 命令与内置命令撞名 → 启动期 `CommandConflictError` 同 Phase 9 规则

### FR-8 内置样板（`skills/builtin/`）

| skill | mode | tools | 说明 |
|---|---|---|---|
| commit | shared | run_command | git status/diff 分析 → 生成规范提交信息 → 执行 commit |
| review | shared | run_command, read_file | 审查未提交改动或指定目标，按严重程度列问题 |
| test | fork | run_command, read_file | 独立对话跑测试套件 → 失败摘要回流（history: 5） |

## 不变量

- I-1 启动期全量校验：frontmatter/白名单错误全在启动可见，不带病运行
- I-2 skill 工具 `is_system_tool` 恒在：任何白名单配置下激活入口不死锁
- I-3 fork 不嵌套：fork 对话中 skill 工具不可用
- I-4 激活态对 AgentLoop 零侵入：SOP 走 ReminderPolicy 通道，loop.py 不改签名
- I-5 `/clear` 后无残留：active 集、专属工具、白名单收窄一并复位
- I-6 单文件解析失败绝不影响其他 skill 与启动

## 错误与降级

| 场景 | 行为 |
|---|---|
| frontmatter 坏/缺字段 | 跳过该文件 + 启动 warn 行 |
| 白名单引用不存在工具 | 启动 warn 行 + 该 skill 禁用 |
| 专属工具撞内置名 | 记 errors + 该 skill 禁用 |
| 专属工具 subprocess 超时/非零退出 | ToolResult(is_error=True) 回灌 |
| 激活不存在的 skill | tool_result 错误 + 可用名列表 |
| fork 模型 provider 创建失败 | 报错回流主历史（is_error） |
| skill 源文件被删（热更新时） | 记 errors，激活失败提示 |
