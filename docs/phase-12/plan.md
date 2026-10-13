# MewCode · Phase 12 实施计划（Plan）——SubAgent 系统

> 按 [spec.md](spec.md) 落地。先写测试 → 实现 → 跑验证 → 提交。

## 架构决策

- **复用 Phase 10 的 fork 骨架**：skills/manager 里已有"独立 conv+loop"的雏形；
  SubAgent 把它泛化——种子来源（空 vs 对齐历史）、system 装配（角色正文 vs 父 system 复用）、
  工具集（role 多层过滤 vs 父 allowed）抽为 runner 参数。
- **notices 走 reminder 通道而非插消息**：后台完成时主 conv 可能停在任意位置，
  插 user 消息会破坏 tool_use/tool_result 配对；reminder 注入末条 user 天然安全。
- **permission_ask 复用主通道**：后台任务弹确认靠已有串行锁防抢输入；
  无人值守由角色 permission_mode 声明，不另设开关。
- **`_align_seed` 上提**：`skills/manager.py` → `conversation.align_seed`，
  skills 与 subagent 共用同一边界对齐规则。
- **手动切后台 = `_KeyWatcher` 加 \x02**：\x1b/\x03 取消、\x02 置 detach_event；
  `ToolContext.detach_event: threading.Event` 前台等待轮询消费，每次 agent 调用前清零。

## 模块拆分

```
src/mewcode/subagent/
├── model.py     # AgentRole + frontmatter 解析 + scan() 四层合并
├── runner.py    # run_role/run_fork：子 ctx/conv/loop 装配 + 事件归集 → (text, usage)
├── manager.py   # TaskInfo + BackgroundManager：spawn/list/get/notices/cancel_all
└── tool.py      # AgentTool：参数分流、前台等待（超时/detach 转后台）、后台返回
```

接线点：`conversation.py`（align_seed 上提）、`tools/base.py`（ctx.detach_event）、
`app.py`（扫描+装配+/_KeyWatcher 加键+/tasks+NoticeReminder+agent_runner 注入）、
`commands/builtins.py`（/tasks）、`hooks/engine.py`（agent_runner 回调）。

## 关键流程

```
前台 agent(type=role) 调用
  └→ runner 起子 loop（独立 ctx/conv/perm，共享 provider/hooks/rules）
      └→ asyncio.wait_for(task, timeout)
           ├─ 完成 → tool_result(text + usage)
           ├─ 超时 → manager.spawn 接管 → "已转后台 tN"
           └─ detach_event 置位 → 同上转后台

后台任务完成
  └→ manager 回调：status/result/usage 落表 + notices.append
      └→ NoticeReminder.reminder_for → 下轮末条 user <system-reminder>
```

## 风险与对策

| 风险 | 对策 |
|---|---|
| 子 agent 权限确认与主输入抢 prompt | 复用主 permission_ask + ask_session 串行锁（已有） |
| 后台完成时 conv 交替被破坏 | notices 走 reminder，不插消息 |
| fork 种子头部悬空 tool_result | 复用 align_seed 对齐规则 |
| 子 agent 无限嵌套 | NESTED_DENY 全局禁 agent+skill，allowed_tools 硬拦 |
| Esc 误杀后台任务 | watcher 只 cancel 当前 consume task，detached 任务独立存活 |
| Ctrl+B 残留置位误触下次调用 | agent 工具入口先 detach_event.clear() |

## 任务切分

- T1：`model.py` + `runner.py`（角色加载 + 两种执行路径，可先同步跑通不涉后台）
- T2：`manager.py` + `tool.py`（后台表、三种进入方式、统一工具）
- T3：接线（conversation 上提、ctx 字段、app 装配、/tasks、KeyWatcher、hook agent_runner、builtin explore）
- T4：端到端验收（checklist 逐项）
