# MewCode · Phase 12 验收清单（Checklist）

> 对应 AC1–AC22。跑 `mewcode` 进入 REPL 逐项验证。
> 准备：`.mewcode/agents/greeter.md` 自定义角色（`description: 打招呼`）。
> 自动化覆盖的 AC 标注 [auto]，手动为主标 [manual]。

## A. 工具与分流

- [ ] AC1[auto] 主 Agent 工具列表含 `agent` schema；定义式子 Agent 列表无 agent
- [ ] AC2[auto] `agent(prompt, subagent_type="explore")` → tool_result = 子 agent 末条文本
- [ ] AC3[auto] `subagent_type="non-existent"` → 结构化错误「未知 subagent_type」+ 可用列表
- [ ] AC4[auto] 不传 subagent_type → 子首条 user `<fork_boilerplate>` 起头、历史前缀一致

## B. 嵌套拦截

- [ ] AC5[auto] fork 列表有 agent 但调用 → 「Fork 子 Agent 不能再启动 Agent」
- [ ] AC6[auto] 定义式列表无 agent（ROLE_DENY 剔除）
- [ ] AC19[auto] boilerplate 存在 + agent 调用 → 兜底拦截

## C. 权限模式

- [ ] AC7[manual] 角色写 `permissionMode: dontAsk` → 子 agent 调 run_command 无弹窗直接跑
- [ ] AC8[manual] 不写 dontAsk → 弹审批，前置 `[来自 SubAgent X]` 标识

## D. 后台与超时

- [ ] AC9[auto] `run_in_background:true` → `{task_id, async_launched}` 不阻塞
- [ ] AC10[auto] 前台超时 → `timed_out_to_background` + task_id
- [ ] AC11[manual] 前台跑 agent 按 ESC → 转后台，TUI 不卡（再按 ESC 才取消主 agent）
- [ ] AC12[manual] 后台完成 → 下轮请求 `<task-notification>` 块含 Result

## E. 任务工具

- [ ] AC13[auto] `task_list` → id/name/status/tool_count
- [ ] AC14[auto] `task_get(t1)` 取结果；`task_stop(t1)` → cancelled
- [ ] AC15[manual] `send_message(name, msg)` → done 任务复活重跑 → 新 notification

## F. 角色加载

- [ ] AC16[auto] `.mewcode/agents/explore.md` 覆盖内置版
- [ ] AC21[manual] 自定义角色 disallowedTools/permissionMode/maxTurns/systemPrompt 全生效
- [ ] AC22[auto] 非法 model/permissionMode → warning + fallback，仍可调用

## G. 集成与回归

- [ ] AC17[auto] skill fork 走 `launch_fork` 底座
- [ ] AC18[auto] `enable_subagent_background: false` → fork/后台调用结构化错误
- [ ] AC20[auto] 子 agent 异常 → failed + notification，主程序不崩
- [ ] hook `type: agent` 动作 → 后台 fork 启动（/tasks 可见 kind=hook）
- [ ] 无 agents 目录正常启动；session 退出 running 任务被 cancel；`pytest` 全绿
