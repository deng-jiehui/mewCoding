# MewCode · Phase 3 需求规格（Spec）

> 状态：草案 | 日期：2026-10-09 | 前置：phase-2 已验收（工具系统）

## 1. 背景与目标

Phase 2 后模型只能"一步一停"（调一次工具→拿结果→答复即止），用户得一直催。Phase 3 装上 **Agent Loop**：模型先想、调工具、看结果、继续调整，直到任务完成——从被动应答变成自主干活的 Agent（ReAct 模式）。

## 2. 范围

### 本阶段做

- **AgentLoop**：循环 `stream → 执行工具 → 结果回灌 → 再 stream`，直到停止条件触发
- **停止条件**（`StopReason`）：`completed`（模型不再调工具）/ `max_iterations`（默认 30）/ `cancelled`（用户中断）/ `unknown_tool`（连续 2 轮全调未知工具）/ `error`（流出错）
- **异步事件流**：`AgentEvent`（文本、思考、工具调用、工具结果、轮次、token 用量、结束），Agent 与界面解耦——TUI 只消费事件
- **StreamCollector 双路**：实时把增量推给 UI，同时累积完整响应（正文/调用/用量）供循环与写历史用
- **分批执行**：一次返回多个工具调用时按 `read_only` 分段——连续只读段 `gather` 并发，非只读调用串行，**保持原始顺序**（未知工具按非只读处理）
- **Plan Mode**：`/plan` 只下发 `read_only` 工具 + 计划模式提示词；执行入口再按 `read_only` 硬拦，防模型凭名字瞎调；`/do` 退出回全量工具
- `run_command` 沿用 Phase 2 的执行前确认（不属于新交互式确认）

### 本阶段不做（明确排除）

- 权限系统（细粒度授权规则）
- 上下文压缩 / 超长对话裁剪
- 用户交互式确认的新机制（如计划确认、allowlist 记忆）
- 工具输出的实时流式展示（工具执行状态行已有）
- 子 Agent / 并行任务编排
- 会话持久化

## 3. 功能需求

| 编号 | 需求 | 验收要点 |
|------|------|----------|
| FR-1 | Agent Loop：模型一轮轮调工具直到给出纯文本答复，全程无需用户催 | C-1 |
| FR-2 | `max_iterations` 兜底：超限停止并提示，配置字段 `max_iterations`（默认 30，>0 校验） | C-2 |
| FR-3 | 未知工具防线：连续 2 轮所有调用均为未知工具 → `AgentDone("unknown_tool")` 停止 | C-3 |
| FR-4 | 取消：流式中或工具执行中 Esc/Ctrl+C → `AgentDone("cancelled")`；**未执行的调用补中断结果**保证历史合法 | C-4 |
| FR-5 | 流出错（ProviderError）→ AgentError 事件 + `AgentDone("error")`，REPL 不崩 | C-5 |
| FR-6 | AgentEvent 事件流：TextOut/ThinkOut/ToolCallStart/ToolCallEnd/RoundStart/UsageOut/AgentDone 全量产出 | C-6 |
| FR-7 | 分批执行：连续 `read_only` 段并发 gather，非只读调用串行；**结果顺序与调用顺序一致** | C-7 |
| FR-8 | 每轮完成后写历史：assistant（text+calls）、tool_results；中断补齐规则见 FR-4 | C-8 |
| FR-9 | `/plan`：只下发 read_only 工具，模型只能读不能改；execute 入口对非只读调用硬拦（先判未知工具再判权限）；system 追加计划模式指令；toolbar 显示 `· PLAN` | C-9 |
| FR-10 | `/do`：退出 plan 模式恢复全量工具 | C-10 |
| FR-11 | TUI 状态行：调用开始 `▸ name(摘要)`、结束 `✓/✗`；结束原因非 completed 时提示 | C-11 |
| FR-12 | run_command 确认逻辑不变（拒绝结果照常回灌，不中断循环） | C-12 |

## 4. 非功能需求

- **NFR-1 解耦**：AgentLoop 不 import 任何 TUI/IO 设施；TUI 不碰 provider/tool 细节，只消费 AgentEvent
- **NFR-2 可测试**：循环测试用 FakeProvider（手写 async 生成器喂事件序列），不碰 HTTP
- **NFR-3 顺序保证**：工具结果在历史中的顺序与模型发起顺序一致
- **NFR-4 取消安全**：任何阶段被 cancel，历史都不产生"悬空 tool_use"（必有对应 tool_result）
- **NFR-5 配置**：仅新增可选字段 `max_iterations`（默认 30）

## 5. 关键行为决策

- **结果顺序**：按调用原序回灌（即使并行执行，结果也按原序进历史）
- **中断语义**：半截流响应不入历史；已开始执行的工具允许跑完或被杀，未执行的补"被用户中断"结果——模型下一轮能看到哪些工具没跑
- **Plan Mode 双保险**：specs 过滤决定"下发什么"（软约束），`ToolContext.allow_read_only` 在 `execute` 入口决定"让不让跑"（硬约束）；判定顺序先"未知工具"后"权限拒绝"，错误信息各自明确
- **多调用同轮**与连环调用的区别：同一响应里多个 tool_use 属于一轮，照常执行；连环是"下一轮还想调"——本阶段这正是循环要干的事（Phase 2 的"忽略+提示"逻辑被 Loop 取代，该提示语删除）

## 6. 成功标准

见 [checklist.md](checklist.md)。
