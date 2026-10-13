# MewCode · Phase 12 实施计划（Plan）——SubAgent 系统

> 按 [spec.md](spec.md) 落地，验收标准 AC1–AC22 见 spec 末尾映射表。

## 架构决策

- **双防线嵌套拦截**：定义式直接剔除 agent 工具（列表层）；Fork 保留 agent 工具
  但 `ctx.subagent_kind=="fork"` 拦截（调用层）+ `<fork_boilerplate>` 标记兜底。
  Fork 保留工具是为 schema 稳定与 cache 命中——列表不因身份抖动。
- **ESC 双语义**：`_KeyWatcher` ESC → `subagent_active` 置位则 `detach_event.set()`
  （转后台不取消），否则取消主 task。无新增按键。
- **SubAgentHandle 复活**：后台任务完成不销毁 conv/ctx；`send_message` 对 done 任务
  append user 消息后重跑 loop——同 task_id 续命，结果走新 notification。
- **notices 走 reminder 通道**：`<task-notification>` 注入下轮末条 user，不插消息、
  不破坏 tool_use/result 配对。
- **dontAsk → permissive**：角色 frontmatter `permissionMode` 是声明层，
  引擎 mode 三值不变；声明层多一个 `dontAsk` 别名映射。
- **权限弹窗来源标识**：子 ctx.permission_ask = 包装函数——先 emit
  `[来自 SubAgent {name}] 等待审批` 再委托主通道。
- **`_align_seed` 上提**：`skills/manager` → `conversation.align_seed`，skills/subagent 共用。
- **Skill fork 走底座**：`manager._run` fork 分支 → `subagent.runner.launch_fork`（AC17）。

## 模块拆分

```
src/mewcode/subagent/
├── model.py     # AgentRole + frontmatter 解析（camelCase）+ scan() 四层
├── runner.py    # launch_role/launch_fork → SubAgentHandle；
│                # 事件归集 → (text, usage, tool_count)
├── manager.py   # SubAgentHandle + TaskInfo + BackgroundManager
│                # （spawn/list/get/stop/notices/send_message/cancel_all）
└── tool.py      # AgentTool + TaskList/TaskGet/TaskStop/SendMessage 五件
```

接线点：`conversation.py`（align_seed）、`tools/base.py`（ctx.subagent_kind/
detach_event/fork_marker）、`config.py`（enable_subagent_background）、
`app.py`（扫描+装配+ESC 双语义+NoticeReminder+/tasks+agent_runner）、
`commands/builtins.py`（/tasks）、`hooks/engine.py`（agent_runner）、
`skills/manager.py`（fork 走底座）。

## 关键流程

```
agent(prompt, subagent_type="explore")            # 定义式前台
  └→ runner.launch_role → SubAgentHandle（独立 conv/ctx/perm）
      └→ asyncio.wait_for(task, 120)
           ├─ 完成 → tool_result(终复文本 + usage)
           ├─ 超时/ESC → spawn 接管 → "timed_out_to_background / detached" + tN

agent(prompt)                                     # Fork 强制后台
  └→ launch_fork（boilerplate+对齐种子+父 system）→ spawn → "{t1, async_launched}"

后台完成
  └→ notices.append → NoticeReminder → 下轮 <task-notification>

send_message("explore", "再看下 tests/")
  └→ handle 存活（done）→ conv.add(user) → 重跑 loop → 新 notification
```

## 风险与对策

| 风险 | 对策 |
|---|---|
| 后台完成时 conv 交替破坏 | notices 走 reminder 不插消息 |
| send_message 并发重入 | handle 加 running 锁；running 中调用排队/报错 |
| ESC 语义混淆（想停全部） | 第一次 ESC detach 子 agent，再按取消主 agent |
| skill fork 重构回归 | launch_fork 参数化种子/系统/工具集，跑既有测试 |
| boilerplate 被压缩掉（历史截断） | ctx.fork_marker 字段是主判定，文本标记是兜底+断言锚点 |

## 任务切分

- T1：`model.py`（四层+非法字段 fallback）+ `conversation.align_seed` 上提
- T2：`runner.py`（launch_role/launch_fork/handle/事件归集/隔离装配）
- T3：`manager.py` + 五件工具（agent/task_*/send_message）
- T4：接线（ctx 字段、config 开关、app 装配、ESC 双语义、/tasks、hook、skill 重构、builtin explore）
- T5：端到端验收（checklist 对应 AC1–AC22 逐项）
