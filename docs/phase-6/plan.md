# MewCode · Phase 6 实施计划（Plan）—— MCP 客户端

> 依据 [spec.md](spec.md)。顺序：自底向上（传输→会话→适配→接线），每层可独立测试。

## 1. 文件变更总览

```
src/mewcode/mcp/
├── __init__.py      # McpManager、connect_all、ServerHandle
├── config.py        # ServerConfig + load_mcp_servers 两层 merge + ${VAR}
├── transport.py     # Transport ABC + StdioTransport + HttpTransport + PendingMap
├── session.py       # McpSession：握手 + tools/list + tools/call
└── adapter.py       # McpTool → Tool 接口

src/mewcode/tools/base.py      # +rule_arg 钩子、params_model=None 语义
src/mewcode/tools/command.py   # rule_arg → command 参数
src/mewcode/tools/registry.py  # params_model None 分支
src/mewcode/permission/engine.py # _arg_value → tool.rule_arg 重构
src/mewcode/config.py          # 输出 mcp_servers 加载所需的 config 路径信息
src/mewcode/cli.py             # 装配 + aclose
config.example.yaml            # mcp_servers 示例
tests/fixtures/echo_mcp.py     # stdio 行协议 echo server
tests/test_mcp_*.py            # 分层测试
```

## 2. 模块设计

### 2.1 `transport.py`

```python
class PendingMap:
    """id → asyncio.Future 配对器。"""
    _next: itertools.count
    def new(self) -> tuple[int, Future]      # 分配 id + 登记
    def resolve(self, id, result)            # set_result（不存在则丢弃）
    def reject(self, id, exc)                # set_exception
    def fail_all(self, exc)                  # 关闭兜底：全部 set_exception

class Transport(ABC):
    pending: PendingMap
    async def request(method, params) -> dict   # 发请求等响应；超时移除 pending
    async def notify(method, params) -> None    # 发通知不等响应
    async def aclose() -> None                  # 关传输 + 取消 reader + fail_all

class StdioTransport(Transport):
    # create_subprocess_exec；stdout reader task 逐行 json.loads 分发
    # stderr reader task → deque(maxlen=100) 环形缓冲；连接失败 warning 带尾部行
    # 收到带 id+method 的入站请求 → 回 -32601
    # env = {**os.environ, **server.env}（父环境继承）
    def stderr_tail(self, n=5) -> list[str]

class HttpTransport(Transport):
    # httpx.AsyncClient + Mcp-Session-Id 缓存
    # POST → json / text/event-stream（复用 providers/sse.iter_sse）/ 202
    # SSE 模式：逐事件分发，目标 id 的响应到达即返回
```

超时：request 默认 `self.timeout`（session 层传入，init/list 15s）。

### 2.2 `session.py`

```python
class McpSession:
    def __init__(self, transport): ...
    async def initialize() -> None:
        # request("initialize", {protocolVersion:"2025-03-26",
        #   capabilities:{}, clientInfo:{name:"mewcode", version:VERSION}})
        # → notify("notifications/initialized")
    async def list_tools() -> list[McpToolInfo]
    async def call_tool(name, arguments) -> dict  # 原样返回 result
    state: Literal["connecting","ready","closed"]
```

### 2.3 `adapter.py`

```python
class McpTool(Tool):
    def __init__(self, server_name, info: McpToolInfo, session):
        self.name = f"mcp__{server_name}__{info.name}"
        self.description = info.description or f"[mcp:{server_name}/{info.name}]"
        self._input_schema = info.input_schema          # parameters 直接返回它
        self.params_model = None                         # 跳过本地校验
        self.read_only = bool(info.annotations.get("readOnlyHint"))
        self.sandbox_path_param = None
        self.timeout = session.timeout  # 每-server 配置
    @property
    def parameters(self): return self._input_schema or {"type":"object","properties":{}}
    def rule_arg(self, arguments):  # 紧凑 JSON 供权限规则匹配
        return json.dumps(arguments, sort_keys=True, separators=(",",":"), ensure_ascii=False)
    async def run(self, ctx, arguments):  # kwargs 分支：execute 传 arguments=dict
        result = await self._session.call_tool(info.name, arguments)
        # content 映射：text join / 其他 [mcp:type]；isError → is_error
        # 异常 → ToolResult(f"mcp: {e}", is_error=True)
```

### 2.4 `config.py`

```python
@dataclass(frozen=True)
class ServerConfig:
    name: str
    type: Literal["stdio","http"]
    command: str | None = None
    args: list[str] = ...
    env: dict[str, str] = ...
    url: str | None = None
    headers: dict[str, str] = ...
    timeout: float = 60.0

def load_mcp_servers(project: Path | None, user: Path | None
                     ) -> tuple[dict[str, ServerConfig], list[str]]:
    # 两层各读 mcp_servers map；逐条目校验 + ${VAR} 展开（缺失→警告+空串）
    # 同名项目覆盖用户；返回 (servers, warnings)
```

### 2.5 `__init__.py` McpManager

```python
class McpManager:
    handles: dict[str, ServerHandle]   # ServerHandle{config, transport, session, tools}
    warnings: list[str]
    async def aclose()                 # 逐个 transport.aclose，异常吞掉

async def connect_all(servers, registry) -> McpManager
# 每 server：建 transport → session.initialize → list_tools
#   → 每 tool 注册 McpTool(registry.register)
# 异常 → warning + transport.aclose() 清理 + 继续
```

## 3. 现有代码改造点

| 文件 | 改动 |
|------|------|
| `tools/base.py` | `+rule_arg(arguments) -> str|None`（默认取 sandbox_path_param 值）；`params_model` 类型允许 None |
| `tools/command.py` | `rule_arg` 覆写返回 `arguments.get("command")` |
| `tools/registry.py` | execute：`params_model is None` → 跳过校验，`tool.run(ctx, arguments=raw)` |
| `permission/engine.py` | `_arg_value` 函数删除 → `tool.rule_arg(arguments)` |
| `cli.py` | `load_mcp_servers` + `connect_all` + banner 结果行 + `aclose` finally |
| `config.example.yaml` | `mcp_servers` 示例块 |

## 4. 测试策略

| 层 | 手法 |
|----|------|
| transport | stdio：真子进程 `echo_mcp.py`；http：`httpx.MockTransport` 返 JSON 与 SSE 两种 |
| session | ScriptedTransport（预录响应队列）断言 initialize→initialized→tools/list 顺序 |
| adapter | 假 session 注入，验证 ToolResult 映射/read_only/parameters 透传 |
| config | tmp_path 写两层 yaml，断言 merge 优先级与 ${VAR} |
| 集成 | connect_all 用 fake transport factory → registry 注册 → execute 全链过权限管线 |
| 故障隔离 | 一个 server 握手抛错 → 其余正常注册，warnings 收集 |

## 5. 风险与对策

| 风险 | 对策 |
|------|------|
| SSE 响应中途断流 | iter_sse 自然结束 + pending 超时兜底 |
| 子进程僵尸 | reader task 监测 EOF → terminate + fail_all |
| Mcp-Session-Id 大小写 | httpx headers 本身 case-insensitive |
| server 工具名含 `-` | mcp__ 前缀保留原名，不改名（schema 名无限制） |
| execute 的 `run(**kwargs)` 签名 | McpTool.run(ctx, arguments) 收 dict，registry 特判传参 |
