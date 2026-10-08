# MewCode · Phase 2 需求规格（Spec）

> 状态：已与需求方确认 | 日期：2026-10-09 | 前置：phase-1 已验收

## 1. 背景与目标

给 MewCode 装上**工具系统**：用户提问后，模型不再只能动嘴，而是能读文件、写文件、改文件、执行命令、搜索代码，从聊天机器人变成能干活的 Agent。模型自主决定用哪个工具，MewCode 执行后把结果回灌，模型据此给出回答。

本阶段交付：统一 Tool 接口、六个核心工具、注册中心、双后端的流式工具调用解析、单轮「调用→执行→回灌→答复」闭环。

## 2. 范围

### 本阶段做

- `Tool` 抽象：name / description / parameters(JSON Schema) / `run()`
- 六个工具：`read_file`、`write_file`、`edit_file`、`run_command`、`find_files`、`search_code`
- `ToolRegistry`：集中登记、按名查找、产出中性 `ToolSpec` 列表、统一执行入口（超时 + 异常兜底 → `ToolResult(is_error)`）
- 消息模型升级：`Message.content` 支持结构化 Block（text/tool_use/tool_result），两个 provider 各自翻译
- 流式工具调用解析：参数 JSON 碎片拼接，产出完整 `ToolCallDone` 事件；一个响应支持多个并行 tool call
- 单轮闭环：tool_use → 执行 → tool_result 回灌 → 模型再答一次 → 结束
- `edit_file` 原文唯一匹配替换，0 次 / N 次匹配都给可重试的明确错误
- `run_command` 执行前终端 y/n 确认
- 工具输出统一截断 2000 行 / 30KB，截断带标注

### 本阶段不做（明确排除）

- 连环调用 / Agent Loop（模型拿到结果后又发 tool_use → **忽略并 TUI 提示**）
- 权限系统（除 run_command 确认外不做细粒度授权）
- 工具并行执行（多个 tool call 顺序执行）
- 会话持久化、checkpoint/undo
- read_file 的 PDF/图片/二进制理解（二进制 → 报错文本）
- 工具的流式输出（run_command 跑完才返回，不实时刷）

## 3. 功能需求

| 编号 | 需求 | 验收要点 |
|------|------|----------|
| FR-1 | 六个工具注册即用，模型可自主发起调用 | C-1 |
| FR-2 | 工具参数 JSON Schema 随请求发出（anthropic `tools` / openai `tools`） | C-2 |
| FR-3 | 流式工具调用解析：分片的 JSON 参数正确拼接还原；一个响应多个 call 全部收齐 | C-3, C-4 |
| FR-4 | 工具执行结果（含错误）以规范格式回灌历史，模型基于结果给出答复 | C-5 |
| FR-5 | `edit_file`：唯一匹配才替换；0 匹配报"未找到原文"；N 匹配报"匹配 N 处" | C-6 |
| FR-6 | `run_command`：执行前 TUI 确认；y 执行、n/其他拒绝（回灌"用户拒绝"）；超时（默认 60s）→ 错误结果 | C-7, C-8 |
| FR-7 | 工具异常（文件不存在、权限、非法参数等）→ `ToolResult(is_error=True)` 回灌，REPL 不崩 | C-9 |
| FR-8 | 输出截断：>2000 行或 >30KB 截断并标注 | C-10 |
| FR-9 | 第二轮 tool_use → 不执行，TUI 提示"连环调用 Phase 3 支持" | C-11 |
| FR-10 | TUI 展示工具调用：`▸ name(参数摘要)` → `✓ N 行` / `✗ 错误摘要` | C-12 |
| FR-11 | 中断规则同 Phase 1；工具执行中 Ctrl+C 取消执行 | C-13 |
| FR-12 | 多轮记忆兼容：含 tool_use/tool_result 的历史在两个后端都能正常续聊 | C-14 |

## 4. 非功能需求

- **NFR-1**：新增工具 = 一个 `Tool` 子类 + `registry.register()` 一行，provider/TUI 零改动
- **NFR-2**：路径类工具默认以**启动目录**（`Path.cwd()`）为根；模型给的相对/绝对路径都支持
- **NFR-3**：工具结果只回灌模型必要信息；stdout/stderr 合并标注返回
- **NFR-4**：搜索类工具默认排除 `.git` `node_modules` `.venv` `venv` `__pycache__` `dist` `build` `*.egg-info`
- **NFR-5**：单元测试不依赖网络与真实模型（MockTransport 回放 SSE）
- **NFR-6**：run_command 执行用户的命令串，确认环节是**唯一**安全闸；文档中注明风险

## 5. 关键行为决策（已确认）

- **确认范围**：仅 `run_command` 弹 `执行 "..." ? [y/N]`；write/edit 直接执行
- **shell**：跟随系统 —— Windows `cmd /c`，POSIX `sh -c`；配置不加字段
- **超范围处理**：第二轮 tool call 忽略 + 提示
- **截断上限**：2000 行 / 30KB，先到先截
- **空参数工具**：`input` 缺省按 `{}` 处理
- **tool_use 在流中的渲染**：不与正文混排，stream 结束后按顺序逐个执行、逐个打印状态行

## 6. 成功标准

见 [checklist.md](checklist.md)。
