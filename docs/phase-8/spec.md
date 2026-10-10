# MewCode · Phase 8 规格说明（Spec）——分层记忆

> 目标：新会话启动自动恢复项目知识与用户偏好，Agent 从「每次失忆」变「越用越懂你」。
> 三套机制：项目指令文件（手写）+ 会话存档（JSONL）+ 自动笔记（LLM 提取）。

## 范围

**做**：三层指令文件 + @include；JSONL 会话存档与恢复；四类自动笔记 + 索引注入。

**不做**：向量库 / RAG 检索；团队记忆同步；会话内手动编辑笔记的 UI（用文本编辑器即可）；记忆导入导出。

## 术语

- **指令文件**：`MEWCODE.md`，手写 Markdown，进系统提示
- **会话存档**：`.mewcode/sessions/{id}.jsonl`，对话逐消息追加
- **笔记**：`memory/` 下单文件 Markdown（frontmatter + 正文）
- **索引**：`MEMORY.md`，每笔记一行，注入系统提示

## 功能需求

### FR-1 项目指令文件（`memory/instructions.py`）

三层加载，按优先级拼进系统提示（项目级在前）：

| 层 | 路径 | 根域 |
|---|---|---|
| 项目根 | `{cwd}/MEWCODE.md` | cwd |
| 项目配置 | `{cwd}/.mewcode/MEWCODE.md` | cwd |
| 用户级 | `~/.mewcode/MEWCODE.md` | `~/.mewcode` |

- `@relpath` 行（行首 `@` 后跟路径）→ 内联展开为目标文件内容
- 约束：嵌套深度 ≤5；visited 集合防环（已展开的绝对路径不再二次展开，原地保留该行并附注 `[include 跳过：循环]`）；解析后路径必须留在**本层根域**内，跳出 → 跳过并附注 `[include 跳过：越界]`；目标不存在 → 附注 `[include 跳过：不存在]`
- 拼接产物经 `build_system(extra_modules=)` 进系统提示，`cache=False`
- 启动加载一次；文件改动重启生效（不做 watch）

### FR-2 会话存档（`memory/session.py`）

#### 写入

- 位置：`{cwd}/.mewcode/sessions/`；文件名 `{id}.jsonl`，id = `YYYYMMDD-HHMMSS-xxxx`（4 位随机 hex 防同秒撞车）
- 行协议（每行一条 JSON）：
  - `{"t":"m","role":...,"content":[blocks...]}` —— 消息追加
  - `{"t":"compact"}` —— 历史被重建的标记行；标记后**逐条重发当前全量历史的 m 行**（加载时从最后标记之后读，格式与正常消息行统一）
- ContentBlock 序列化：`text` / `tool_use{id,name,input}` / `tool_result{tool_use_id,content,is_error}` / `reminder{text}`（压缩边界消息也在历史里，必须能往返）
- 追加打开-写-关，不保持句柄；每行 `flush() + os.fsync()` 物理落盘（崩溃只丢最后一行）；单行失败不阻塞后续（best-effort，记 warning）

#### `Conversation` 监听钩子

- 构造注入：`Conversation(listener=None)`——最小侵入、未注入时零开销；`add`/`add_assistant`/`add_tool_results` → `message_added(msg)`；`replace_range`/`clear` → `history_rebuilt()`
- `SessionStore` 实现该协议：前者追加 m 行，后者追加 compact 标记行 + 当前历史逐条 m 行
- `/clear` → 换发新 session id 新文件（旧文件仍可 resume）

#### 元信息（无 meta 文件）

- 列表项全扫描 JSONL 得出：id=文件名、m 行数=消息数、标题=首条 user 文本截 60 字、mtime=文件时间

#### 恢复（`/resume`）

- `/resume` 无参 → 按 mtime 倒序列最近 20 个（序号 + id + 时间 + 消息数 + 标题）
- `/resume N` 或 `/resume <id前缀>` → 加载：
  1. 解析所有行：坏行跳过（计数 warning）；定位最后一条 compact 标记，从其后的 m 行重建（无标记则全部 m 行）
  2. **悬空配对修复**：遍历 assistant 的 ToolUseBlock id，若其 tool_result 不在紧邻后续消息中 → 从该 assistant 消息起整体截断
  3. 重建 `conv`（`replace_range(0, len, msgs)`）
  4. est 超阈值 → 走一遍 `compactor.before_request`（自动 margin）
  5. mtime 距今 >12h → 历史尾追加 `ReminderBlock`：「本次会话恢复自 N 小时/天前，注意上下文时效」
  6. 换发新 session id 继续写（旧文件封存）
- 启动 GC：`sessions/` 内 mtime >30 天的文件直接删除

### FR-3 自动笔记（`memory/notes.py`）

#### 存储

- 项目域 `{cwd}/.mewcode/memory/` + 用户域 `~/.mewcode/memory/`；各含 `MEMORY.md` 索引 + 笔记文件
- 笔记文件名 `{type}_{slug}.md`（slug = name 清洗小写化）；frontmatter 用 `yaml.safe_dump` 生成（防 name 含冒号等特殊字符炸格式）：
  ```yaml
  ---
  name: <名称>
  description: <一句话描述>
  type: user|feedback|project|reference
  ---
  ```
- 四类语义：`user` 用户偏好 / `feedback` 纠正与反馈 / `project` 项目知识 / `reference` 外部资料指向

#### 索引

- `MEMORY.md` 由**代码扫描目录重生成**：每笔记一行 `- [name](file.md) — description`（按文件名排序）
- 上限 200 行 / 25KB：超出时截断并在头部附 `[索引超上限截断]` 警告行
- 两个域的索引各作为一个 `SystemBlock` 注入系统提示（`cache=False`），每次 `ask()` 重读 —— 新笔记下一轮自然生效

#### 更新调用

- 触发（满足其一即发起，`asyncio.create_task` 后台执行不阻塞交互）：
  - **周期**：每累计 5 个 `AgentDone("completed")` 回合
  - **关键词**：本轮 user 消息含显式记忆意图（`记住|记一下|别忘了|remember|keep in mind|note that`，大小写不敏感）——保证显式请求不被周期漏掉
- 输入：本轮 user 文本 + assistant 终复文本 + 两个域的现有索引
- system prompt 要点：只挑"值得跨会话记住"的信息；宁可不记；四类定义；输出 JSON ops 数组
- ops 协议：
  ```json
  [{"op":"write","scope":"user|project","type":"user|feedback|project|reference","name":"..","desc":"..","body":".."},
   {"op":"delete","scope":"..","type":"..","name":".."}]
  ```
- 应用：`write` → 写 `{type}_{slug}.md`（同名覆盖=更新）；`delete` → 删对应文件
- 之后重生成两份 MEMORY.md
- 失败处理：LLM 调用异常 / JSON 解析失败 / 缺字段 → 整体丢弃，最多 stderr dim 一行，绝不打断会话

### FR-4 接线与配置

- `config` 新增：`memory_enabled: bool = True`、`session_persist: bool = True`
- `/memory` 命令：显示两个域的当前索引（无则提示空）
- `/resume`/`/compact` 等命令与压缩共存：resume 重建后 `seen_ids`/`replacements` 账本由 Offloader 正常重建（新视图评估）
- `.gitignore` 加 `.mewcode/sessions/`、`.mewcode/memory/`、`MEWCODE.md`?——**不**，`MEWCODE.md` 应入版本库共享给团队，只 ignore sessions/memory

## 不变量

- I-1 存档 append-only：任何时刻文件尾部可截断不损坏已写入行
- I-2 历史唯一改写口 `replace_range` → compact 标记行紧随其后，加载永不还原已压缩段
- I-3 指令文件只读：Agent 任何工具不得写 `MEWCODE.md`（由权限规则约束，不特殊编码）
- I-4 笔记更新是后台任务：取消/失败不影响主循环事件流
- I-5 索引即目录真相：`MEMORY.md` 内容必然等于扫描产物，不允许手工编辑漂移（加载时若文件缺失直接扫描生成）
- I-6 主循环零侵入：`loop.py` 不引入任何记忆相关代码；所有注入发生在请求组装阶段（`build_system`/`extra_modules`），笔记更新是 `AgentDone` 后的后台任务

## 错误与降级

| 场景 | 行为 |
|---|---|
| 指令文件读失败 | 跳过该层 + warning，其余层正常 |
| sessions 目录无写权限 | 存档禁用 + warning，对话正常 |
| JSONL 单行坏 | 跳过该行继续 |
| 整文件不可解析 | 当空会话处理 |
| 笔记 LLM 调用失败 | 丢弃本次更新，无用户感知 |
| 索引超上限 | 截断 + 警告行，不丢笔记本体 |
