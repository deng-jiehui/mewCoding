# MewCode · Phase 12 验收清单（Checklist）

> 手动验收用。跑 `mewcode` 进入 REPL 逐项验证。准备：`.mewcode/agents/greeter.md`
> 写个自定义角色（`description: 打招呼`，正文让它固定回复"你好我是greeter"）。

## C-1 角色加载与覆盖

- [ ] 启动无报错；`/tasks` 可用（空列表）
- [ ] `.mewcode/agents/` 写 `explore.md` 同名覆盖内置 → `agent(type=role, role=explore)` 用的是项目版
- [ ] 写个坏文件（缺 description）→ 启动 warning 行，其余角色正常

## C-2 定义式执行

- [ ] 对话中说"派 explore 看一下项目结构"→ 模型调 `agent(type=role, role=explore)`
- [ ] 子 agent 输出带 `[tN·explore]` 前缀标识
- [ ] 完成后 tool_result 含结果文本 + usage 行
- [ ] explore 尝试调 `run_command` → 被白名单拦（allowed_tools 硬拦报错回流）

## C-3 Fork 式执行

- [ ] 对话中先说几轮上下文，再让模型 `agent(type=fork, prompt=...)` → 立即返回 `task tN 已启动`
- [ ] fork 能看到父历史（让它回答"我刚才说了什么"验证）
- [ ] 完成后下轮请求注入 notices（`<system-reminder>` 里带结果摘要）

## C-4 后台三种进入

- [ ] `background: true` → 立即返回 tN
- [ ] 前台超时（起个慢任务 + 小 timeout）→ 自动转后台，返回"已转后台"
- [ ] 前台跑 agent 时按 **Ctrl+B** → 转后台，返回 tN（Esc 仍走取消主流程）

## C-5 任务表与回流

- [ ] `/tasks` 列表：id/状态/耗时/标题
- [ ] 起两个后台任务 → `/tasks` 显示 running；完成后 done + 结果可 `/tasks N` 查看
- [ ] notices 在下轮请求注入（后台完成后随便发一句，观察 `<system-reminder>`）

## C-6 隔离与共享

- [ ] 子 agent 里模型想调 `agent` 再派生 → 被 NESTED_DENY 拦（工具不存在/allowed 外）
- [ ] 子 agent `permission_mode: default` 的角色调写工具 → 主通道弹出权限确认（串行锁生效）
- [ ] 子 agent 的 token 用量独立累计（`/tasks N` 里 usage 字段）

## C-7 Hook 对接

- [ ] hooks.yaml 写 `user_message` + `type: agent` 动作 → 发消息后 agent_runner 起 fork 后台跑（`/tasks` 可见 kind=hook）

## C-8 回归

- [ ] 无 `.mewcode/agents/` 目录也能正常启动、对话、工具调用
- [ ] Esc 取消主 agent 不杀已 detached 的后台任务
- [ ] session 退出时 running 任务被 cancel（不悬挂）
- [ ] 全量 `pytest` 绿
