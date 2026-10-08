# MewCode · Phase 1 任务清单（Task）

> 按 [plan.md](plan.md) 拆解。每个任务完成后应能独立验证（测试通过或命令可跑）。
> 工作方式：每任务 = 写测试（如有）→ 实现 → 跑验证 → 提交。

## T1 项目脚手架

**文件**：`pyproject.toml`、`.gitignore`、`src/mewcode/__init__.py`、`src/mewcode/__main__.py`、`src/mewcode/cli.py`（占位）、`src/mewcode/prompt.py`、`config.example.yaml`

**要点**：

- `git init`，`.gitignore`：`__pycache__/`、`*.egg-info/`、`.venv/`、`mewcode.yaml`（防真实 key 入库）
- pyproject：hatchling 后端，`requires-python = ">=3.10"`，`[project.scripts] mewcode = "mewcode.cli:main"`，`[tool.pytest.ini_options] asyncio_mode = "auto"`
- `cli.py` 占位：`def main(): print("mewcode 0.1.0")`；`__main__.py` 调 `main()`
- `config.example.yaml`：spec §5 的完整样例 + 中文注释

**验证**：`pip install -e ".[dev]"` 后 `mewcode` 与 `python -m mewcode` 均打印版本号。

---

## T2 SSE 解析器

**文件**：`src/mewcode/providers/sse.py`、`tests/test_sse.py`

**Produces**：`ServerSentEvent(event, data)`、`async iter_sse(response) -> AsyncIterator[ServerSentEvent]`

**测试用例**（test_sse.py）：

```python
def make_response(body: bytes) -> httpx.Response:
    return httpx.Response(200, content=body)

async def collect(body: bytes) -> list[ServerSentEvent]:
    return [e async for e in iter_sse(make_response(body))]

async def test_single_event():
    evts = await collect(b"data: hello\n\n")
    assert evts == [ServerSentEvent(event="message", data="hello")]

async def test_named_event_and_multiline_data():
    evts = await collect(b"event: delta\ndata: l1\ndata: l2\n\n")
    assert evts[0].event == "delta" and evts[0].data == "l1\nl2"

async def test_comment_and_crlf_and_eof_flush():
    evts = await collect(b": ping\r\ndata: a\r\n\r\ndata: b")  # 末尾无空行也要 flush
    assert [e.data for e in evts] == ["a", "b"]
```

**实现要点**：按行读 `response.aiter_lines()`；`:` 开头跳过；`field:` 后值去一个前导空格；空行 dispatch；`event` 缺省 `"message"`；无 data 的空事件不 yield。

**验证**：`pytest tests/test_sse.py -v` 全绿。

---

## T3 配置加载

**文件**：`src/mewcode/errors.py`、`src/mewcode/config.py`、`tests/test_config.py`、`config.example.yaml`（已在 T1）

**Consumes**：T1 脚手架 ｜ **Produces**：`Config` dataclass、`find_config_path()`、`load_config()`、`ConfigError`

**测试用例**：

```python
def test_load_minimal(tmp_path):
    p = tmp_path / "mewcode.yaml"
    p.write_text("protocol: openai\nmodel: gpt-4o\nbase_url: https://api.openai.com/v1\napi_key: k\n")
    cfg = load_config(p)
    assert cfg.protocol == "openai" and cfg.max_tokens == 8192 and cfg.thinking_budget == 0

def test_env_expansion(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_KEY", "secret")
    p = tmp_path / "c.yaml"
    p.write_text("protocol: openai\nmodel: m\nbase_url: u\napi_key: ${MY_KEY}\n")
    assert load_config(p).api_key == "secret"

def test_missing_field_and_bad_protocol_and_undefined_env(tmp_path, monkeypatch):
    # 三个用例分别断言 ConfigError，消息含字段名/变量名
    ...

def test_thinking_budget_must_be_lt_max_tokens(tmp_path):
    ...  # thinking_budget: 9000, max_tokens: 8192 → ConfigError

def test_find_path_order(tmp_path, monkeypatch):
    ...  # --config 优先 > ./mewcode.yaml > ~/.mewcode/config.yaml
```

**实现要点**：

```python
_ENV_RE = re.compile(r"\$\{(\w+)\}")
api_key = _ENV_RE.sub(lambda m: os.environ[m.group(1)]  # KeyError → ConfigError(f"环境变量 {name} 未定义")
                      , raw)
```

YAML 用 `yaml.safe_load`；所有校验失败抛 `ConfigError` 且消息指明具体字段。

**验证**：`pytest tests/test_config.py -v` 全绿。

---

## T4 Provider 基类 + 工厂

**文件**：`src/mewcode/providers/base.py`、`src/mewcode/providers/factory.py`、`src/mewcode/providers/__init__.py`

**Produces**（后续任务依赖这些符号）：`Message`、`ThinkingDelta`、`TextDelta`、`Done`、`StreamEvent`、`Provider`、`create_provider(config)`

**要点**：接口按 plan §3.1/3.7 原样实现；`__init__.py` re-export 上述符号；factory 对未知 protocol 抛 `ConfigError`。

**验证**：`python -c "from mewcode.providers import create_provider, Provider; print('ok')"`；factory 冒烟测试可并入 T5 测试文件。

---

## T5 AnthropicProvider

**文件**：`src/mewcode/providers/anthropic.py`、`tests/test_anthropic.py`

**Consumes**：T2 `iter_sse`、T4 基类、T3 `Config`

**测试用例**（用 MockTransport 断言请求 + 回放 SSE）：

```python
SSE_BODY = (
    b'event: message_start\ndata: {"type":"message_start"}\n\n'
    b'event: content_block_start\ndata: {"type":"content_block_start","index":0,"content_block":{"type":"thinking","thinking":""}}\n\n'
    b'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"thinking_delta","thinking":"想一下"}}\n\n'
    b'event: content_block_stop\ndata: {"type":"content_block_stop","index":0}\n\n'
    b'event: content_block_start\ndata: {"type":"content_block_start","index":1,"content_block":{"type":"text","text":""}}\n\n'
    b'event: content_block_delta\ndata: {"type":"content_block_delta","index":1,"delta":{"type":"text_delta","text":"你好"}}\n\n'
    b'event: content_block_delta\ndata: {"type":"content_block_delta","index":1,"delta":{"type":"text_delta","text":"！"}}\n\n'
    b'event: content_block_stop\ndata: {"type":"content_block_stop","index":1}\n\n'
    b'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":12}}\n\n'
    b'event: message_stop\ndata: {"type":"message_stop"}\n\n'
)

async def test_stream_events():
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=SSE_BODY)))
    cfg = Config(protocol="anthropic", model="m", base_url="https://api.anthropic.com",
                 api_key="k", thinking_budget=2048)
    events = [e async for e in AnthropicProvider(cfg, client).stream([Message("user", "hi")])]
    assert events == [ThinkingDelta("想一下"), TextDelta("你好"), TextDelta("！"),
                      Done("end_turn", {"output_tokens": 12})]
```

另需断言：请求 URL 为 `{base}/v1/messages`、含 `x-api-key` / `anthropic-version` 头、body 中 `thinking.budget_tokens == 2048` 且**无** `temperature` 字段；`error` 事件与非 200 各抛 `ProviderError`。

**实现要点**：

- `client.stream("POST", url, headers=..., json=body)` 上下文管理器；`response.raise_for_status()` 失败 → 读 `aread()` body 片段包进 `ProviderError`
- 循环 `async for evt in iter_sse(response)`，`json.loads(evt.data)`，按 plan §3.5 表映射
- `message_delta` 里缓存 `stop_reason` 与 `usage`，`message_stop` 时 yield `Done`

**验证**：`pytest tests/test_anthropic.py -v` 全绿。

---

## T6 OpenAIProvider

**文件**：`src/mewcode/providers/openai.py`、`tests/test_openai.py`

**Consumes**：同 T5

**测试用例**：

```python
SSE_BODY = (
    b'data: {"choices":[{"delta":{"reasoning_content":"推理中"},"index":0}]}\n\n'
    b'data: {"choices":[{"delta":{"content":"答案"},"index":0}]}\n\n'
    b'data: {"choices":[{"delta":{},"finish_reason":"stop","index":0}],"usage":{"total_tokens":9}}\n\n'
    b'data: [DONE]\n\n'
)
# 期望事件：[ThinkingDelta("推理中"), TextDelta("答案"), Done("stop", {"total_tokens":9})]
```

另断言：`Authorization: Bearer k` 头、URL `{base}/chat/completions`、`[DONE]` 后流结束、非 200 → `ProviderError`。

**实现要点**：`iter_sse` 的 data 逐条 `json.loads`；`[DONE]` → yield `Done` 并 return；`delta` 缺省 `{}`，`reasoning_content`/`content` 可能同 chunk 出现都要处理。

**验证**：`pytest tests/test_openai.py -v` 全绿。

---

## T7 Conversation

**文件**：`src/mewcode/conversation.py`、`tests/test_conversation.py`

**测试**：add 多条 → messages 顺序正确；`messages` 返回副本（外部改不动内部）；clear 后为空。

**验证**：`pytest tests/test_conversation.py -v` 全绿。

---

## T8 TUI 主循环 + 接线

**文件**：`src/mewcode/tui/renderer.py`、`src/mewcode/tui/app.py`、`src/mewcode/cli.py`（补全）

**Consumes**：全部前序任务

**要点**：

- `StreamRenderer` 按 plan §3.9 状态机实现；构造注入 `Console`，测试可用 `Console(file=io.StringIO())` 断言样式分段（至少测：纯 text 流、thinking→text 转换各打印一次分隔符）
- `run_repl`：`PromptSession(history=FileHistory(Path.home()/".mewcode"/"history"), auto_suggest=AutoSuggestFromHistory())`；bottom_toolbar=f"{cfg.protocol} · {cfg.model}"
- 流式请求在 `patch_stdout()` 内；stream 包成 `asyncio.Task`，`try/except asyncio.CancelledError`；中断用 `session.app` 的 key binding（Esc / C-c → `task.cancel()`）；ProviderError → rich 红字 `console.print(f"[red]错误：{e}[/]")`
- 中断时 `conversation` 回滚 user 消息？——按 spec §6：半截 assistant 不入历史，user 消息保留
- `cli.main`：`--config`、`--version`；`ConfigError` → exit(2)；`asyncio.run(run_repl())`
- 启动横幅：`prompt.render_banner(console, protocol=..., model=...)`（猫 + 版本/后端信息 Panel，文件已建）
- `config.system_prompt` 未配置时用 `prompt.SYSTEM_PROMPT` 兜底

**验证**：`pytest` 全绿 + 手动：`mewcode` 启动出横幅，斜杠命令工作。

---

## T9 端到端真实 API 验收

**前置**：真实 `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` 环境变量

- 用 `config.example.yaml` 复制两份真实配置（不提交 git）
- 按 [checklist.md](checklist.md) 逐项验收勾选

---

## 进度追踪

| 任务 | 状态 |
|------|------|
| T1 脚手架 | ☑ `da426b8` |
| T2 SSE 解析器 | ☑ `d3638de` |
| T3 配置加载 | ☑ `7bffcfb` |
| T4 Provider 基类/工厂 | ☑ `0cd7496` |
| T5 AnthropicProvider | ☑ `df187a1` |
| T6 OpenAIProvider | ☑ `32d6a5f` |
| T7 Conversation | ☑ `1895258` |
| T8 TUI + 接线 | ☑ `1cc6391` |
| T9 端到端验收 | ☐ 待真实 API key |
