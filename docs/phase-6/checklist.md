# MewCode · Phase 6 验收清单（Checklist）

> 手动验收用。全勾后 Phase 6 完成。

## 配置层

- [ ] C-1 `mewcode.yaml` 声明 stdio server（command+args+env），启动后工具可用
- [ ] C-2 `~/.mewcode/config.yaml` 与项目级同名 server，项目级字段生效（覆盖验证）
- [ ] C-3 env/headers 值 `${VAR}` 展开正确；变量缺失 → 启动警告 + 空串，不崩溃
- [ ] C-4 坏条目（缺 command/url、非 map）→ 警告跳过，其余 server 正常连接
- [ ] C-5 无 `mcp_servers` 配置 → 零警告静默启动

## 连接与发现

- [ ] C-6 stdio server 握手成功：`initialize → initialized → tools/list` 三步
- [ ] C-7 HTTP server（Streamable）握手成功；`Mcp-Session-Id` 后续请求携带
- [ ] C-8 启动输出显示 `mcp: {name} ✓ {N} tools`
- [ ] C-9 某 server 连接失败 → 输出 `✗` 原因，其余 server 正常，REPL 照常进

## 工具调用

- [ ] C-10 MCP 工具在模型调用下正常返回文本结果（`mcp__server__tool` 名称）
- [ ] C-11 远端返回 `isError:true` → UI 显示 ✗ 错误行，Agent Loop 继续
- [ ] C-12 MCP 工具走权限管线：default 模式弹 HITL；规则 `allow mcp__srv__t(*)` 直放行
- [ ] C-13 `readOnlyHint:true` 的工具 Plan Mode 可用；无标注的工具 Plan Mode 被拒
- [ ] C-14 Agent 拒绝后可调整：MCP 调用被拒 → 模型换策略继续

## 生命周期与健壮性

- [ ] C-15 REPL 正常退出后 stdio 子进程已终止（任务管理器无残留）
- [ ] C-16 MCP server 中途崩溃：后续调用返回 error ToolResult，REPL 不崩
- [ ] C-17 取消（Esc）正等待的 MCP 调用 → 任务取消，不悬挂
- [ ] C-18 全量 `pytest` 通过（含 169 既有测试回归）

## 文档

- [ ] C-19 spec/plan/task 与实现一致（实现中如有偏差已回改文档）
- [ ] C-20 `config.example.yaml` 含 `mcp_servers` 完整示例与注释
