# MewCode · Phase 6 需求规格（Spec）—— MCP 客户端

## 1. 背景与目标

Phase 2–5 让 Agent 有了工具系统和权限防线，但工具集是写死的六个内置工具。外部能力（数据库、浏览器、私有 API）无法接入。

本阶段实现 **MCP（Model Context Protocol）客户端**：用户在配置文件声明 Server 列表，启动时自动握手、发现工具、包装注册进 ToolRegistry。Agent 侧完全无感——MCP 工具和内置工具走同一条权限管线、同一个事件流。

## 2. 范围

**做**：

- 两种传输：本地子进程 stdio（行分隔 JSON-RPC）、远程 Streamable HTTP（POST + SSE 响应）
- JSON-RPC 2.0 收发：请求带递增 id，响应按 id 路由回等待方（Future 配对）
- 会话三步：initialize 握手 → notifications/initialized → tools/list；调用走 tools/call
- McpTool 适配层：远端 inputSchema/annotation → Tool 接口字段
- McpManager：多 Server 连接缓存、批量启动、单点故障隔离、退出清理
- `mcp_servers` 配置：用户级 + 项目级两层 map 合并，`${VAR}` 展开

**不做**：MCP 的 resources / prompts / sampling / roots 能力；Server 健康检查与自动重连；工具列表变更通知（notifications 变化忽略）；GET 长连接（server→client 主动请求，回 -32601 错误即可）；OAuth 认证。

## 3. 协议摘要

### 3.1 消息格式

```json
// 请求
{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {...}}
// 通知（无 id，不期待响应）
{"jsonrpc": "2.0", "method": "notifications/initialized"}
// 响应（按 id 关联请求）
{"jsonrpc": "2.0", "id": 1, "result": {...}}
{"jsonrpc": "2.0", "id": 1, "error": {"code": -32600, "message": "..."}}
```

### 3.2 握手序列

```
client → server:  initialize {protocolVersion, capabilities:{}, clientInfo:{name:"mewcode"}}
server → client:  {protocolVersion, capabilities, serverInfo}   ← 采用 server 返回版本
client → server:  notifications/initialized                     ← 通知，无响应
client → server:  tools/list {}                                 ← 此后可 tools/call
server → client:  {tools:[{name, description, inputSchema, annotations?}]}
```

协议版本：客户端发送 `2025-03-26`（广泛兼容的基线版本）；若 server 返回不同版本则采用 server 版本继续。

### 3.3 传输差异

| | stdio | Streamable HTTP |
|--|-------|-----------------|
| 通道 | 子进程 stdin/stdout | POST `url` |
| 分帧 | 行分隔 JSON（每行一条消息） | 响应体整体是 JSON **或** `text/event-stream`（SSE data 事件载荷为 JSON-RPC） |
| 请求头 | 无 | `Content-Type: application/json`、`Accept: application/json, text/event-stream` |
| 会话 | 进程生命周期 | `Mcp-Session-Id` 响应头，后续请求必须携带 |
| 通知响应 | 写后即忘 | POST 通知，期待 202 Accepted |
| server→client | 同管道收到请求/通知 | GET 长连接（本阶段不实现） |

### 3.4 请求/响应异步配对

- 每个 transport 维护 `pending: dict[id, Future]`；`send_request()` 分配 id、登记 Future、写消息，返回 Future
- 后台 reader（stdio 读循环 / HTTP 单次响应解析）按 `id` 给对应 Future `set_result`/`set_exception`
- 收到带 `id`+`method` 的 server→client 请求 → 回 `error: {code:-32601, message:"not supported"}`（防止 server 挂起）
- 收到无 `id` 的通知 → 忽略（不处理 tools/list_changed 等）
- transport 关闭/断开 → 所有 pending Future 兜底 `set_exception`（不泄漏，等待方拿到错误而非悬挂）
- 请求超时 → 移除 pending + 抛超时错误

## 4. 功能需求

### FR-1 StdioTransport

- `asyncio.create_subprocess_exec(command, *args, env={os.environ 叠加声明 env}, stdin=PIPE, stdout=PIPE)`
- 写：`stdin.write(json.dumps(msg) + b"\n")`；读：reader task `async for line in proc.stdout` → `json.loads` → 按 id 分发
- stderr 用独立 reader task 排水到有界环形缓冲（`deque(maxlen=100)`）：不读会撑满管道缓冲卡死子进程；留最后 100 行供调试。连接/握手失败时把尾部几行拼进 warning；`ServerHandle.stderr_tail()` 可取
- 关闭：`proc.terminate()`，超时后 `proc.kill()`；进程退出码非 0 → 连接失败警告
- 子进程意外死亡 → pending Future 全部 set_exception，server 标记失联

### FR-2 HttpTransport

- 每请求一个 POST（httpx.AsyncClient 共享连接池）
- 响应 Content-Type 分流：
  - `application/json` → 解析单条 JSON-RPC 响应
  - `text/event-stream` → 走 `providers/sse.iter_sse` 收集 `data:` 载荷，逐条 `json.loads` 按 id 分发，直到目标 id 的响应到达
  - 202 Accepted（通知类）→ 立即返回
- `initialize` 响应头 `Mcp-Session-Id` 缓存，后续请求自动携带
- 关闭：尽力发送 `notifications/cancelled`？否——直接 `aclose()` httpx client；可选发 DELETE 但失败忽略（本阶段只做静默关闭）

### FR-3 McpSession

- `initialize()` → `notifications/initialized` → 就绪；握手超时 15s
- `list_tools()` → `[{name, description, inputSchema, annotations}]`，超时 15s
- `call_tool(name, arguments)` → `{content:[...], isError?}`；tools/call 超时由 McpTool.timeout 控制（默认 60s，server 配置可覆盖）
- 会话状态机：connecting → ready → closed；非 ready 状态调用 tools/call 直接抛错

### FR-4 McpTool 适配层

- 命名：`mcp__{server}__{tool}`（沿用 Claude Code 约定，防与内置工具冲突）
- `description`：远端原样透传（为空给占位 `[mcp:{server}/{tool}]`）
- `parameters`：透传远端 `inputSchema`（**不走 pydantic**——远端自己会校验，本地 schema 转换得不偿失；校验失败作为 ToolResult error 回灌）
- `params_model = None` 语义新增：registry.execute 跳过本地参数校验，原始 arguments 直接传 `run(ctx, arguments)`
- `read_only` ← `annotations.readOnlyHint`（缺省 False：串行执行 + Plan Mode 拒绝）
- `sandbox_path_param = None`（无本地路径概念）
- `rule_arg(arguments)` → `json.dumps(arguments, sort_keys=True, separators=(",",":"))` 紧凑串——规则可写 `allow mcp__github__*(*)`、`deny mcp__fs__write_file(*"path":"C:\\Windows"*)`；HITL 弹窗 detail 显示同串
- `run()` → `session.call_tool` → 结果映射：
  - `content` 中 `type:"text"` 块 join(`\n`) 为 content
  - `image`/`audio`/`resource` 块 → `[mcp:{type} 内容]` 占位
  - `isError:true` → `ToolResult(content, is_error=True)`
  - 异常（超时/断连/JSON-RPC error）→ `ToolResult(f"mcp: {e}", is_error=True)`——不炸 Agent Loop

### FR-5 McpManager 生命周期

- `connect_all(servers: dict[str, ServerConfig]) -> McpManager`：逐 server try/except：
  - 创建 transport → `session.initialize()` → `list_tools()` → 包装 McpTool 注册进 registry
  - 失败 → 收 warning `"mcp {name}: {原因}"`、关闭半截连接、继续下一个
- `aclose()`：逐个关闭 transport（stdio terminate→kill、http aclose），异常忽略
- 每 server 一份 ServerConfig 的 `timeout`（默认 60s）控制该 server 全部工具的调用超时
- tools 数量 >0 的 server 才算连接成功（list_tools 返回空也算成功——0 tools）

### FR-6 配置两层合并

- `load_mcp_servers(project_path, user_path)`：分别从 `~/.mewcode/config.yaml` 与项目 `mewcode.yaml`（或 --config 指定文件）读 `mcp_servers` map；**同名项目级覆盖用户级**
- Server 条目：

```yaml
mcp_servers:
  fs:
    command: npx                              # type 缺省：有 command → stdio
    args: ["-y", "@modelcontextprotocol/server-filesystem", "."]
    env: {FS_KEY: "${FILESYSTEM_KEY}"}
  api:
    type: http                                # 显式 type 优先
    url: "https://mcp.example.com/rpc"
    headers: {Authorization: "Bearer ${TOKEN}"}
    timeout: 120
```

- `type` 推断顺序：显式 `type` > 有 `command` → stdio > 有 `url` → http > 缺两者 → warning 跳过
- `${VAR}` 展开：env/headers 值里支持；**变量缺失 → warning + 展开为空串**（不发送字面 `${VAR}`，也不让整个启动崩溃）
- 条目非 map / stdio 缺 command / http 缺 url → warning 跳过该 server，不影响其他
- 配置文件 YAML 坏 → warning，该层视为空

### FR-7 权限管线集成

- MCP 工具走完整管线：黑名单(不适用) → 沙箱(sandbox_path_param=None 跳过) → 规则（按 `rule_arg` 紧凑 JSON 匹配）→ 模式 → HITL
- HITL 弹窗 detail = 紧凑 JSON 参数串
- `a`/`p` 记规则时 pattern 取该 JSON 串（无 glob 元字符时即精确匹配）
- **Engine 重构**：`_arg_value` 的 run_command 特判收编——`Tool.rule_arg(arguments)` 默认实现返回 sandbox path 值，`run_command` 覆写返回 command，`McpTool` 覆写返回 JSON；engine 调 `tool.rule_arg(arguments)` 零特判

### FR-8 启动接线

- `cli.py`：装配顺序 `registry → permission → mcp.connect_all → run_repl`
- 连接结果输出（banner 后）：`mcp: fs ✓ 3 tools` / `mcp: api ✗ 连接失败: ...` / 无配置静默跳过
- REPL 退出路径 `finally` 里 `await manager.aclose()`

## 5. 非功能需求

- mcp/ 层零 TUI 依赖；连接失败只收 warning 不 raise
- 后台 reader task 必须在 transport.aclose 中显式取消，不留泄漏
- stdio 测试用真实 python 子进程 fixture（`tests/fixtures/echo_mcp.py`）；HTTP 用 `httpx.MockTransport` 模拟 JSON/SSE 双响应模式
- MCP 工具的 registry.execute 超时与内置工具同机制（Tool.timeout）

## 6. 关键决策记录

| 决策 | 结论 | 理由 |
|------|------|------|
| params_model=None 跳过校验 | 不转 JSON Schema→pydantic | 转换复杂且远端自校验，失败回灌是标准循环 |
| 协议版本发 2025-03-26 | 基线版本 + 采用 server 返回值 | 最大兼容；tools-only 不需要高版本特性 |
| GET 长连接不做 | server→client 请求回 -32601 | 本阶段只要 tools/call；监听流徒增复杂度 |
| readOnlyHint 缺省 False | 保守按有副作用 | 宁错杀不放行，Plan Mode 下安全 |
| rule_arg 紧凑 JSON | 让规则可对 MCP 参数模式匹配 | 无 sandbox path 可匹配，JSON 是天然候选 |
| env/headers 缺变量 → 空串+警告 | 容忍策略 | 与 rules 加载的宽容哲学一致；不给启动埋炸点 |
| mcp_servers 独立 merge | 不动 load_config 主路径 | 必填字段语义不变；只把 map 合并做成附加层 |
| stderr→有界环形缓冲 | reader task 排水 + 保留尾 100 行 | 不读会管道死锁；全量落盘过重；尾部几行进 warning 足够定位启动失败 |
