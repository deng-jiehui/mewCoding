# MewCode · Phase 6 任务清单（Task）

> 按 [plan.md](plan.md) 拆解。每任务：写测试 → 实现 → 跑验证 → 提交。

## T1 transport 层（PendingMap + Stdio + Http）

**文件**：`src/mewcode/mcp/transport.py`、`tests/fixtures/echo_mcp.py`、`tests/test_mcp_transport.py`

- `PendingMap`：`new/resolve/reject/fail_all`
- `Transport` ABC：`request/notify/aclose`
- `StdioTransport`：子进程行协议读写、stdout/stderr 双 reader task（stderr→有界环形缓冲）、入站请求回 -32601、terminate/kill、`stderr_tail()`
- `HttpTransport`：POST + Accept 双类型、JSON/SSE/202 三分流、`Mcp-Session-Id` 缓存携带
- `echo_mcp.py` fixture：读 stdin 行 JSON-RPC，支持 initialize/tools/list/tools/call(echo) 的脚本化应答

**测试要点**：

```python
# PendingMap：resolve 命中、fail_all 全 exception
# stdio：真子进程 request/response 配对；通知无响应不挂
# stderr：子进程写 stderr 后被读进环形缓冲（stderr_tail 可取）；大量 stderr 输出不死锁
# http(JSON)：MockTransport 返 {"jsonrpc":"2.0","id":N,"result":...}
# http(SSE)：MockTransport 返 data: {...}\n\n 流
# session-id：initialize 响应头带 id，后续请求断言携带
# 入站 server 请求 → 回 -32601
```

**验证**：`pytest tests/test_mcp_transport.py` 全绿。

---

## T2 McpSession 握手 + 调用

**文件**：`src/mewcode/mcp/session.py`、`tests/test_mcp_session.py`

- `initialize`：protocolVersion `2025-03-26` + clientInfo + capabilities:{}；收 server 版本采用
- `notifications/initialized` 通知
- `list_tools` / `call_tool`；状态机 connecting→ready→closed
- 握手/列表超时 15s

**测试要点**（ScriptedTransport 按断言队列响应）：

- 握手顺序：initialize → initialized 通知 → tools/list
- protocolVersion 采用 server 返回值
- 未 ready 调 call_tool → 抛错
- JSON-RPC error 响应 → 抛 McpError 含 code/message

**验证**：`pytest tests/test_mcp_session.py` 全绿。

---

## T3 McpTool 适配 + Tool.rule_arg 重构

**文件**：`src/mewcode/mcp/adapter.py`、`tools/{base,command}.py`、`tools/registry.py`、`permission/engine.py`、`tests/test_mcp_adapter.py` + 回归

- `McpTool`：命名 `mcp__srv__tool`、parameters 透传、params_model=None、readOnlyHint→read_only、rule_arg→紧凑 JSON
- `Tool.rule_arg(arguments)` 默认实现（sandbox path）；command.py 覆写 command；engine 删 `_arg_value`
- `registry.execute`：params_model None → 跳过校验，`run(ctx, arguments=raw)`
- 结果映射：text join、非文本 `[mcp:type]`、isError→is_error、异常→error ToolResult

**测试要点**：

```python
# 透传：parameters == 远端 inputSchema；name 前缀正确
# read_only：annotations.readOnlyHint=True → True；缺省 → False
# rule_arg：{"b":1,"a":2} → '{"a":2,"b":1}'（排序紧凑）
# execute 全链：McpTool + PermissionEngine(default,ask→y) → run 收到 dict
# 远端 isError → ToolResult.is_error；call_tool 抛错 → error 结果不炸 loop
# 规则匹配：allow mcp__srv__t(*) → allow；deny mcp__srv__t(*"k":"v"*) → deny
# run_command/文件类 rule_arg 回归：旧测试全绿
```

**验证**：`pytest tests/test_mcp_adapter.py tests/test_engine.py tests/test_rules.py` 全绿。

---

## T4 config 两层合并 + cli 接线

**文件**：`src/mewcode/mcp/config.py`、`src/mewcode/mcp/__init__.py`、`cli.py`、`config.example.yaml`、`tests/test_mcp_config.py`

- `ServerConfig` + `load_mcp_servers(project, user)`：type 推断、必填校验、`${VAR}` 展开（缺失→警告+空串）、项目覆盖用户
- `McpManager`/`connect_all`：逐 server try/except、注册进 registry、`aclose`
- `cli.py`：banner 后输出 `mcp: name ✓ N tools / ✗ 原因`；退出 finally `aclose`
- `config.example.yaml`：`mcp_servers` 示例

**测试要点**：

```python
# merge：同名 server 项目层字段盖用户层
# type 推断：command→stdio；url→http；缺两者→warning 跳过
# ${VAR}：有定义展开、无定义→""+warning
# connect_all：fake transport 工厂，一 server 握手炸 → 其余注册成功 + warnings
# aclose：所有 transport aclose 被调
```

**验证**：`pytest` 全量绿 + 手动 smoke。

---

## T5 端到端验收

- 手动场景按 checklist C-1~C-14 逐项过
- 重点：真起一个 stdio MCP server（如 `@modelcontextprotocol/server-filesystem` 或自写 echo）走通全流程；一个坏配置不影响其他 server
- 更新 task/checklist，最终提交

---

## 进度追踪

| 任务 | 状态 |
|------|------|
| T1 transport 层 | ☑ |
| T2 McpSession | ☑ |
| T3 适配+重构 | ☑ |
| T4 配置+接线 | ☑ |
| T5 端到端验收 | ☐ |
