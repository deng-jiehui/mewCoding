# MewCode · Phase 2 实现方案（Plan）

> 对应 [spec.md](spec.md) ｜ 任务拆解见 [task.md](task.md)

## 1. 架构变化

```
tui/app.py  ask() 流程扩展：
  stream(messages, tools=registry.specs())
    ├─ TextDelta → 渲染
    └─ ToolCallDone → 收集
  stream 结束后若有 calls：
    for call: ▸ 打印调用行 → (run_command 确认) → registry.execute → ✓/✗
    tool_result 入历史 → 第二次 stream（不带 tools 结果继续要工具则忽略+提示）
    → 渲染正文 → assistant 消息入历史

providers/   消息模型升级 + ToolCallDone 事件 + tools 参数
tools/       Tool ABC / ToolContext / ToolResult / ToolRegistry + 六工具
```

## 2. 新增/改动文件

```
src/mewcode/
├── providers/
│   ├── base.py        # 改：ContentBlock 体系 + ToolCallDone 事件 + ToolSpec
│   ├── anthropic.py   # 改：tools→API 格式；tool_use 块流式解析；block 序列化
│   └── openai.py      # 改：同上（tool_calls / role:"tool" 展开）
├── tools/
│   ├── __init__.py    # 公共符号 + default_registry()
│   ├── base.py        # Tool ABC / ToolResult / ToolContext / ToolSpec
│   ├── registry.py    # ToolRegistry + 统一截断
│   ├── file_tools.py  # read_file / write_file / edit_file
│   ├── command.py     # run_command
│   └── search.py      # find_files / search_code
├── conversation.py    # 改：add_tool_use / add_tool_results 便捷方法
└── tui/app.py         # 改：单轮工具闭环 + 确认交互 + 状态行
tests/
├── test_tools_files.py test_tools_command.py test_tools_search.py
├── test_registry.py
└── test_anthropic_tools.py test_openai_tools.py   # 流式 tool_use 解析 + 消息序列化
```

## 3. 接口定义

### 3.1 providers/base.py（扩展）

```python
# ---- 结构化消息内容 ----
@dataclass
class TextBlock:   text: str
@dataclass
class ToolUseBlock:    id: str; name: str; input: dict
@dataclass
class ToolResultBlock: tool_use_id: str; content: str; is_error: bool = False

ContentBlock = Union[TextBlock, ToolUseBlock, ToolResultBlock]

@dataclass
class Message:
    role: Role                          # "user" | "assistant"
    content: str | list[ContentBlock]   # str 简写 = [TextBlock(str)]

# ---- 流式事件新增 ----
@dataclass(frozen=True)
class ToolCallDone:                     # 一个工具调用块流式收齐
    id: str
    name: str
    input: dict

StreamEvent = Union[ThinkingDelta, TextDelta, ToolCallDone, Done]

@dataclass(frozen=True)
class ToolSpec:                         # 中性工具描述，provider 各自翻译
    name: str
    description: str
    parameters: dict                    # JSON Schema object

class Provider(ABC):
    def stream(self, messages, *, system=None,
               tools: list[ToolSpec] | None = None) -> AsyncIterator[StreamEvent]
```

### 3.2 Anthropic 侧（anthropic.py）

**请求**：`tools=[{name, description, input_schema}]`；`tool_choice` 不传（auto 默认）。
**消息翻译**（`_serialize_message`）：

- `content: str` → `{"role": r, "content": s}`
- list → 逐块映射：`TextBlock`→`{type:"text"}`，`ToolUseBlock`→`{type:"tool_use",id,name,input}`，`ToolResultBlock`→`{type:"tool_result",tool_use_id,content,is_error}`

**流式 tool_use 解析**（`_payload` 外新增解析分支）：

| SSE event | 处理 |
|-----------|------|
| `content_block_start` 且 `content_block.type=="tool_use"` | 记录 `current_tool={id,name}`，开 `json_buf=""` |
| `content_block_delta` 且 `delta.type=="input_json_delta"` | `json_buf += delta.partial_json` |
| `content_block_stop` 且当前在 tool_use 块 | `yield ToolCallDone(id, name, json.loads(buf or "{}"))`；JSON 解析失败 → ProviderError |

**thinking 注意**：thinking 开启 + tool_use 时历史里的 tool_use 块无需 signature 回传（本阶段简化：assistant 消息只回传 tool_use+text，不回传 thinking）。

### 3.3 OpenAI 侧（openai.py）

**请求**：`tools=[{type:"function", function:{name, description, parameters}}]`。
**消息翻译**（`_serialize` 返回 `list[dict]`，一条内部 Message 可展开多条 API 消息）：

- assistant + list 含 ToolUseBlock → `{"role":"assistant","content":文本或null,"tool_calls":[{"id","type":"function","function":{"name","arguments":json.dumps(input)}}]}`
- "user" + ToolResultBlock → 每块展一条 `{"role":"tool","tool_call_id":id,"content":content}`（is_error 不做字段，错误内容写进 content 文本）
- 普通 str → `{"role": r, "content": s}`

**流式解析**：`delta.tool_calls` 按 `index` 累积 `{id, name, arguments_str}`；`finish_reason=="tool_calls"` 或 `[DONE]` 时逐 index `json.loads(arguments_str or "{}")` 产出 `ToolCallDone`。

### 3.4 tools/base.py

```python
@dataclass
class ToolResult:
    content: str
    is_error: bool = False

@dataclass
class ToolContext:
    cwd: Path                                # 启动目录
    confirm: Callable[[str, str], Awaitable[bool]] | None  # (tool名, 展示串) -> bool

class Tool(ABC):
    name: str; description: str
    params_model: type[BaseModel]          # pydantic 生成 JSON Schema + 校验入参
    @property
    def parameters(self) -> dict           # → params_model.model_json_schema()
    # 元信息字段（策略标注，供后续阶段消费）
    category: Literal["read","write","execute"] = "read"
    is_concurrency_safe: bool = False      # 可并行执行（Phase 3+）
    is_system_tool: bool = False           # 框架内部工具
    should_defer: bool = False             # 延迟加载
    # 行为字段
    requires_confirmation: bool = False
    timeout: float = 60.0
    def confirm_text(self, kwargs) -> str:  # 生成给人看的确认串
    async def run(self, ctx: ToolContext, **kwargs) -> ToolResult  # kwargs 已过 pydantic 校验
```

### 3.5 tools/registry.py

```python
class ToolRegistry:
    def register(self, tool: Tool) -> None
    def get(self, name: str) -> Tool | None
    def specs(self) -> list[ToolSpec]
    async def execute(self, ctx, name, arguments: dict) -> ToolResult:
        # 未知名 → ToolResult("未知工具: x", is_error)
        # 参数校验（params_model.model_validate，错误压成字段级提示）→ is_error
        # requires_confirmation 且 ctx.confirm → await confirm，拒 → ToolResult("用户拒绝执行", is_error=True)
        # asyncio.wait_for(tool.run, tool.timeout 或默认) → 超时 is_error
        # except Exception → ToolResult(f"{type(e).__name__}: {e}", is_error)
        # 出口统一 truncate()

def truncate(text: str, max_lines=2000, max_bytes=30*1024) -> str  # 截断+标注
```

### 3.6 六个工具（参数 schema 与行为）

| name | parameters | 行为要点 |
|------|-----------|----------|
| `read_file` | `path*`, `offset`(起行1基), `limit` | utf-8 读；二进制/不存在→is_error；输出 `行号→内容`（cat -n 风格用 `│`）；截断标注 |
| `write_file` | `path*`, `content*` | 自动 `mkdir -p` 父目录；返回"已写入 N 字节" |
| `edit_file` | `path*`, `old_string*`, `new_string*` | `count==0`→"未找到原文，请确认文件内容或先用 read_file 查看"；`count>1`→"原文匹配 N 处，请增加上下文使其唯一"；`==1`→替换写回 |
| `run_command` | `command*`, `timeout`(秒,默认60) | `requires_confirmation=True`，confirm_text=命令串；`create_subprocess_shell`；输出 `exit code`+`stdout`+`stderr` 合并；超时 kill→is_error |
| `find_files` | `pattern*`, `path`(默认cwd) | `Path.glob`（`**` 递归）；排除目录清单；结果相对路径排序，限 500 条 |
| `search_code` | `pattern*`(正则), `path`, `include`(glob) | 逐文件 `re.search` 逐行；输出 `file:line: 内容`；非法正则→is_error；跳过二进制与排除目录 |

排除集：`.git node_modules .venv venv __pycache__ dist build *.egg-info .pytest_cache`（目录名匹配）。

### 3.7 conversation.py 扩展

```python
def add_assistant(self, text: str, tool_calls: list[ToolUseBlock] | None = None)
    # content = [TextBlock?] + tool_calls blocks
def add_tool_results(self, results: list[ToolResultBlock])
    # role="user" 一条消息装所有 result（anthropic 要求；openai 序列化时展开）
```

### 3.8 tui/app.py 改动

`ask()` 重组为 `_stream_once()`（返回收集到的 text 与 tool_calls）：

```
calls = []
async for ev in stream(messages, tools=specs):   # 第一轮
    TextDelta→渲染+收集; ToolCallDone→calls.append; Done→done
if calls and done:
    emit "▸ name(摘要)" 状态行（摘要=首参数值截40字）
    for call in calls: registry.execute → ToolResultBlock
        emit "✓ 返回 N 行" / "✗ 摘要"
    conv.add_tool_results(...)
    第二轮 stream（仍带 tools，模型可能继续要）→ 渲染文本；
        若又产 ToolCallDone → 收完流后 emit "（检测到连环调用，Phase 3 支持）" 并丢弃
assistant 消息入历史：text + 第一轮 calls 的 ToolUseBlock（顺序：text 在前）
```

**确认交互**：`ctx.confirm` 实现为 `session.prompt_async("执行 {cmd}? [y/N] ")`（执行阶段不在 patch_stdout 内，prompt 可用），返回 `ans.lower()=="y"`。

**历史入写时机**：第一轮流完整（done=True）且产生了 calls → 先 `add_assistant(text, calls)` 再执行、再 `add_tool_results`；若第一轮被中断/出错 → 半截不入历史（沿用 Phase 1 规则）。

## 4. 错误处理

| 场景 | 行为 |
|------|------|
| 工具不存在 / 参数缺必填 / 类型错 | `ToolResult(is_error)` 回灌，模型可自我纠正 |
| 工具执行抛异常 | 同上（`TypeError: ...` 等原样信息） |
| 执行超时 | `ToolResult("执行超时（Ns）", is_error)` |
| 用户拒绝 run_command | `ToolResult("用户拒绝执行该命令", is_error)` |
| 流中 tool_use JSON 碎片解析失败 | ProviderError（协议层坏了，非模型问题） |
| 第二轮 tool call | 丢弃 + TUI 提示（不入历史、不执行） |

## 5. 测试策略

| 模块 | 重点用例 |
|------|----------|
| registry | execute 正常/未知名/缺参数/异常/超时/确认拒绝；specs() 结构 |
| file_tools | read 行号/offset/limit/不存在/二进制；write 建目录/覆写；edit 0/N/1 匹配 |
| command | echo 成功；非0退出码；超时 kill；cwd 生效 |
| search | glob `**`、排除目录；正则匹配格式 `f:l: c`、include 过滤、非法正则 |
| anthropic tools | tool_use 流解析（碎片跨包）；tools 字段序列化；tool_result 消息翻译 |
| openai tools | tool_calls 碎片按 index 累积；role:"tool" 展开；arguments JSON 字符串化 |
| conversation | add_assistant(text+calls)、add_tool_results 的消息形态 |

## 6. 实现顺序

T1 base 扩展 → T2 两 provider（翻译+流解析）→ T3 tools 基类+registry → T4 file_tools → T5 command → T6 search → T7 app 接线 → T8 验收
