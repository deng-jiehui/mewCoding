# MewCode · Phase 1 实现方案（Plan）

> 对应 [spec.md](spec.md) ｜ 任务拆解见 [task.md](task.md)

## 1. 架构总览

分层单向依赖，上层不感知协议细节：

```
┌─────────────────────────────────────────┐
│ tui/app.py      异步 REPL 主循环         │
│ tui/renderer.py 流式渲染（样式/分段）    │
├─────────────────────────────────────────┤
│ conversation.py 消息历史                 │
├─────────────────────────────────────────┤
│ providers/      统一 Provider 接口       │
│   base.py       ABC + StreamEvent 类型   │
│   factory.py    protocol → Provider     │
│   anthropic.py  /v1/messages + thinking │
│   openai.py     /chat/completions       │
│   sse.py        SSE 行 → 事件           │
├─────────────────────────────────────────┤
│ config.py       YAML → Config           │
└─────────────────────────────────────────┘
```

## 2. 目录与文件职责

```
mewCoding/
├── pyproject.toml
├── config.example.yaml
├── .gitignore
├── docs/phase-1/{spec,plan,task,checklist}.md
├── src/mewcode/
│   ├── __init__.py          # __version__
│   ├── __main__.py          # python -m mewcode → cli.main
│   ├── cli.py               # argparse(--config) → 加载配置 → 启动 TUI
│   ├── prompt.py            # SYSTEM_PROMPT / CAT_BANNER / render_banner
│   ├── config.py            # 查找/解析/校验 YAML，${ENV} 展开
│   ├── conversation.py      # Conversation：消息历史增删查
│   ├── errors.py            # ConfigError / ProviderError
│   ├── providers/
│   │   ├── __init__.py      # 导出 base/factory 公共符号
│   │   ├── base.py          # Message / StreamEvent / Provider ABC
│   │   ├── sse.py           # iter_sse() 行解析器
│   │   ├── anthropic.py     # AnthropicProvider
│   │   ├── openai.py        # OpenAIProvider
│   │   └── factory.py       # create_provider(config) -> Provider
│   └── tui/
│       ├── __init__.py
│       ├── app.py           # run_repl() 主循环
│       └── renderer.py      # StreamRenderer 事件→终端输出
└── tests/
    ├── test_sse.py
    ├── test_config.py
    ├── test_anthropic.py
    ├── test_openai.py
    └── test_conversation.py
```

## 3. 核心接口定义

### 3.1 providers/base.py

```python
Role = Literal["user", "assistant"]

@dataclass
class Message:
    role: Role
    content: str

# ---- 流式事件（判别联合）----
@dataclass(frozen=True)
class ThinkingDelta:          # 思考内容增量（thinking / reasoning）
    text: str

@dataclass(frozen=True)
class TextDelta:              # 正文增量
    text: str

@dataclass(frozen=True)
class Done:                   # 流正常结束（一定最后一个事件）
    stop_reason: str | None
    usage: dict | None

StreamEvent = ThinkingDelta | TextDelta | Done
# 注意：协议错误不放进事件流，直接抛 ProviderError —— 错误路径走异常更简单

class Provider(ABC):
    @abstractmethod
    async def stream(
        self,
        messages: list[Message],
        *,
        system: str | None = None,
    ) -> AsyncIterator[StreamEvent]: ...
```

### 3.2 errors.py

```python
class MewCodeError(Exception): ...
class ConfigError(MewCodeError): ...      # 配置缺失/非法 → 启动即报错退出
class ProviderError(MewCodeError):        # API/网络/解析错误 → TUI 捕获，不退出
```

### 3.3 config.py

```python
@dataclass
class Config:
    protocol: Literal["anthropic", "openai"]
    model: str
    base_url: str
    api_key: str            # 已做 ${ENV} 展开后的值
    thinking_budget: int = 0
    max_tokens: int = 8192
    system_prompt: str | None = None
    request_timeout: float = 120.0

def find_config_path(cli_path: str | None) -> Path          # 搜索顺序见 spec §FR-2
def load_config(path: Path) -> Config                        # 解析+校验，非法抛 ConfigError
```

校验规则：`protocol` 必须 ∈ {anthropic, openai}；四核心字段非空；`thinking_budget < max_tokens`（>0 时）；数值字段可转数字。`${VAR}` 未定义 → ConfigError 指明变量名。

### 3.4 providers/sse.py

```python
@dataclass
class ServerSentEvent:
    event: str              # event: 字段值，缺省 "message"
    data: str               # 多行 data 用 \n 连接

async def iter_sse(response: httpx.Response) -> AsyncIterator[ServerSentEvent]:
    # 按 SSE 规范逐行解析：忽略空 field、':' 开头注释行；
    # 空行 dispatch 一个事件；流结束时 flush 残余 buffer
```

### 3.5 providers/anthropic.py

```python
class AnthropicProvider(Provider):
    def __init__(self, config: Config, client: httpx.AsyncClient | None = None): ...
    # client 可注入 → 测试塞 MockTransport
```

- `POST {base_url}/v1/messages`
- 请求头：`x-api-key`、`anthropic-version: 2023-06-01`
- body：`{model, max_tokens, messages, stream: true}`；`system_prompt` → 顶层 `system`；`thinking_budget > 0` → `thinking: {"type": "enabled", "budget_tokens": N}`（此时不传 temperature）

**事件映射**（SSE `event:` → StreamEvent）：

| SSE event | data.delta.type | → StreamEvent |
|-----------|-----------------|---------------|
| `content_block_delta` | `thinking_delta` | `ThinkingDelta(delta.thinking)` |
| `content_block_delta` | `text_delta` | `TextDelta(delta.text)` |
| `content_block_delta` | `signature_delta` | 忽略 |
| `message_delta` | — | 缓存 stop_reason/usage |
| `message_stop` | — | `Done(stop_reason, usage)` |
| `message_start` `content_block_start/stop` `ping` | — | 忽略 |
| `error` | — | 抛 `ProviderError` |

### 3.6 providers/openai.py

```python
class OpenAIProvider(Provider):
    def __init__(self, config: Config, client: httpx.AsyncClient | None = None): ...
```

- `POST {base_url}/chat/completions`（base_url 约定含 /v1）
- 请求头：`Authorization: Bearer {api_key}`
- body：`{model, messages, stream: true, stream_options: {include_usage: true}}`；system → `messages[0] role=system`

**事件映射**（每个 `data:` 是一个 JSON chunk；`data: [DONE]` 结束）：

| chunk 内容 | → StreamEvent |
|------------|---------------|
| `choices[0].delta.reasoning_content` | `ThinkingDelta` |
| `choices[0].delta.content` | `TextDelta` |
| `data: [DONE]` | `Done(stop_reason=缓存的finish_reason, usage)` |
| `choices[0].finish_reason` / `usage` 字段 | 缓存 |

### 3.7 providers/factory.py

```python
_PROVIDERS: dict[str, type[Provider]] = {
    "anthropic": AnthropicProvider,
    "openai": OpenAIProvider,
}

def create_provider(config: Config) -> Provider
    # 未知 protocol → ConfigError（config 已校验，这里是双保险）
```

### 3.8 conversation.py

```python
class Conversation:
    def __init__(self) -> None: self._messages: list[Message] = []
    def add(self, role: Role, content: str) -> None
    @property
    def messages(self) -> list[Message]     # 返回副本
    def clear(self) -> None
```

### 3.9 tui/renderer.py

```python
class StreamRenderer:
    """把 StreamEvent 流渲染成终端输出。可注入 Console 便于测试。"""
    def __init__(self, console: Console) -> None: ...
    def begin(self) -> None                 # 每个回复周期开始（打印空行分隔）
    def feed(self, event: StreamEvent) -> None
    def end(self) -> None                   # 补换行
```

分段样式规则（内部状态机 `None → thinking → text → done`）：

- 首个 `ThinkingDelta` 到达：打印 `╭ thinking` 样式头（dim italic），内容 dim 打印
- 首个 `TextDelta` 到达且之前有 thinking：先 `\n╰─\n\n` 收尾，再切默认样式
- `TextDelta`：默认色 `console.print(text, end="")`
- 无 thinking 直接来 text：不打印任何分隔符

### 3.10 tui/app.py

```python
async def run_repl(config: Config, provider: Provider) -> int:
    """主循环：prompt_async 读输入 → 路由斜杠命令/发起流式请求 → 渲染。"""
```

- `PromptSession`：`FileHistory(~/.mewcode/history)`、`AutoSuggestFromHistory`、bottom_toolbar 显示 `protocol · model`
- 流式期间：渲染在 `patch_stdout()` 上下文内进行（保证 prompt 不被冲掉）；`asyncio.Task` 包 stream 循环，`CancelledError` → 中断提示，不写历史
- 按键：流式期间 Esc/Ctrl+C 取消 task（用 prompt_toolkit `Application` 的 key binding 或捕获 KeyboardInterrupt）；空 prompt 上 Ctrl+C 仅清行；Ctrl+D 退出
- 斜杠命令在 `handle_command(text) -> bool`（True=已处理）里分派：`/help` 打印命令表、`/clear` → `conversation.clear()`、`/exit` `/quit` → 返回退出

### 3.10.1 prompt.py

```python
SYSTEM_PROMPT: str          # config.system_prompt 缺省时的兜底系统提示词
CAT_BANNER: str             # 启动横幅 ASCII 猫
def render_banner(console: Console, *, protocol: str, model: str) -> None
```

### 3.11 cli.py

```python
def main() -> None:
    # argparse: --config PATH, --version
    # ConfigError → stderr 红字 + exit(2)
    # KeyboardInterrupt/EOFError → 优雅退出
    # asyncio.run(run_repl(...))
```

## 4. 数据流（一次问答）

```
用户输入 → conversation.add("user", text)
        → provider.stream(messages, system=cfg.system_prompt)
            → httpx.stream POST → iter_sse → 协议映射
        ← StreamEvent 逐个 yield
        → renderer.feed(event) 逐字打印
        → Done → renderer.end()
        → conversation.add("assistant", 累积的完整text)
```

## 5. 错误处理

| 位置 | 错误 | 处理 |
|------|------|------|
| 启动 | 找不到配置 / YAML 非法 / 字段缺失 / `${VAR}` 未定义 | `ConfigError` → stderr + exit(2) |
| 请求 | 连接失败 / 超时 | `ProviderError("网络错误: ...")` → TUI 红字，回 REPL |
| 响应 | 非 2xx | `ProviderError("HTTP 401: {body前200字}")` → 同上 |
| 流中 | SSE/JSON 解析失败、`error` 事件 | `ProviderError` → 同上；已输出部分不入历史 |

## 6. 测试策略

| 模块 | 方法 | 重点用例 |
|------|------|----------|
| sse.py | 纯单测：造 `httpx.Response` 喂 `aiter_lines` | 多行 data、event 字段、注释行、CRLF、流尾无空行 flush |
| config.py | tmp_path 造 yaml | 搜索顺序、缺字段、`${ENV}` 展开/未定义、thinking_budget≥max_tokens |
| anthropic.py | `httpx.MockTransport` 返回录制的 SSE 字节流 | 请求头/body 断言；事件序列断言（含 thinking）；error 事件→ProviderError；非 200 |
| openai.py | 同上 | content/reasoning_content 映射；`[DONE]`；finish_reason/usage 缓存 |
| conversation.py | 纯单测 | add/clear/副本隔离 |
| tui | 手动验收（checklist） | — |

`pytest.ini_options`: `asyncio_mode = "auto"`，`testpaths = ["tests"]`。

## 7. 依赖清单

```toml
dependencies = [
  "httpx>=0.27",
  "PyYAML>=6.0",
  "prompt-toolkit>=3.0.36",
  "rich>=13.7",
]
[dependency-groups] / optional dev:
  "pytest>=8.0", "pytest-asyncio>=0.23"
requires-python = ">=3.10"
```

## 8. 实现顺序

脚手架 → sse（最底层、纯函数）→ errors/config → base/factory → anthropic → openai → conversation → renderer/app/cli → 手测验收。详见 task.md。
