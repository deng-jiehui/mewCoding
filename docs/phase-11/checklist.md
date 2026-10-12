# MewCode · Phase 11 验收清单（Checklist）

> 手动验收用。全勾后 Phase 11 完成。

## 加载与校验

- [ ] C-1 启动时 `.mewcode/hooks.yaml` 坏条目 → warn 行显示，其余正常
- [ ] C-2 `all` + `any` 混写 → 条目跳过 + warning
- [ ] C-3 `async: true` 配 `tool_pre` → 条目跳过 + warning
- [ ] C-4 user 级 `~/.mewcode/hooks.yaml` 与项目级都生效（写两条 session_start prompt 区分）

## 事件触发

- [ ] C-5 `session_start` + prompt → 首轮对话模型表现出已读注入内容
- [ ] C-6 `user_message` + `text(*密码*)` → 说含"密码"的句子时触发，不含时不触发
- [ ] C-7 `assistant_message` → 每轮自然停止后动作执行（如命令写日志文件）
- [ ] C-8 `round_start` + prompt → 模型连续多轮仍被提醒（每轮注入）

## 拦截

- [ ] C-9 `tool_pre` + `tool(run_command)` + `arg(*rm *)` + command 退出 1 → 模型调用 rm 被拦，
      tool_result 为 deny 原因，模型调整策略
- [ ] C-10 同上但 `!arg(*rm *)` → rm 放行其他命令
- [ ] C-11 `tool_post` 动作拿到 `{{result}}` 占位

## 执行控制与热更

- [ ] C-12 `once: true` → 同会话只触发一次
- [ ] C-13 `async: true` 慢命令 → 主流程不卡（立即可继续输入）
- [ ] C-14 `timeout: 2` 睡 10s 命令 → 2s 后超时记日志
- [ ] C-15 会话中改 `hooks.yaml`（加新规则+调大 mtime）→ 不重启即生效
- [ ] C-16 会话中把 `hooks.yaml` 改坏 → 旧规则集继续生效 + warning
- [ ] C-17 故意写抛异常的动作（http 不存在的域名）→ 只有 warn 日志，主流程不中断

## 回归

- [ ] C-18 `pytest` 全量通过（含 365 既有测试回归）
- [ ] C-19 spec/plan/task 与实现一致（偏差已回改文档）
