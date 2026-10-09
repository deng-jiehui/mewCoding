# MewCode · Phase 3 实现方案（Plan）

> 对应 [spec.md](spec.md) ｜ 任务拆解见 [task.md](task.md)

## 1. 架构变化

新增 `agent/` 层作为唯一事件生产者；TUI 从"编排者"降级为"消费者"。

```
cli.py → run_repl(config, provider, registry)
         └─ AgentLoop(provider, registry, ctx, max_iterations)
              .run(conv, system) → AsyncIterator[AgentEvent]
tui/app.py：for ev in agent.run(...) → 按事件类型渲染
```

```
src/mewcode/
├── agent/
│   ├── __init__.py     # 公共符号
│   ├── events.py       # AgentEvent + StopReason
│   ├── collector.py    # StreamCollector（双路）
│   └── loop.py         # AgentLoop
├── tools/registry.py   # specs() 加 category 过滤（plan mode 用）
├── config.py           # 加可选 max_iterations（默认 30）
├── conversation.py     # 不变（沿用 add_assistant/add_tool_results）
└── tui/app.py          # 重写 ask：消费 AgentEvent；/plan /do；确认回调照旧
tests/
├── test_collector.py
└── test_agent_loop.py  # FakeProvider 驱动的循环测试
```

## 2. 接口定义

### 2.1 agent/events.py

```python
StopReason = Literal["completed", "max_iterations", "cancelled", "unknown_tool", "error"]

@dataclass(frozen=True)
class TextOut:      text: str            # 正文增量（→ UI）
@dataclass(frozen=True)
class ThinkOut:     text: str            # 思考增量（→ UI）
@dataclass(frozen=True)
class ToolCallStart: id: str; name: str; input: dict    # 调用已收齐，将执行
@dataclass(frozen=True)
class ToolCallEnd:   id: str; name: str; is_error: bool; summary: str  # 执行完
@dataclass(frozen=True)
class RoundStart:    n: int              # 第 n 轮 LLM 请求开始
@dataclass(frozen=True)
class UsageOut:      usage: dict | None  # 本轮 token 用量
@dataclass(frozen=True)
class AgentError:    message: str        # ProviderError 等
@dataclass(frozen=True)
class AgentDone:     reason: StopReason  # 循环终结（最后一个事件）

AgentEvent = Union[TextOut, ThinkOut, ToolCallStart, ToolCallEnd,
                   RoundStart, UsageOut, AgentError, AgentDone]
```

### 2.2 agent/collector.py（双路收集器）

```python
class StreamCollector:
    """feed(StreamEvent) → AgentEvent | None：推送侧产出 UI 事件，累积侧攒完整响应。"""
    parts: list[str]            # 正文
    calls: list[ToolCallDone]   # 本轮工具调用（provider 层事件，已含完整 input）
    done: bool = False
    stop_reason: str | None
    usage: dict | None

    def feed(self, ev: StreamEvent) -> AgentEvent | None
    # TextDelta→TextOut; ThinkingDelta→ThinkOut; ToolCallDone→收进 calls + ToolCallStart;
    # Done→记 stop_reason/usage + UsageOut
```

### 2.3 agent/loop.py

```python
class AgentLoop:
    def __init__(self, provider: Provider, registry: ToolRegistry, ctx: ToolContext,
                 *, max_iterations: int = 30, unknown_tool_limit: int = 2): ...

    async def run(self, conv: Conversation, *, system: str,
                  tools: list[ToolSpec]) -> AsyncIterator[AgentEvent]:
        """写历史、产事件；最后一个事件必为 AgentDone。"""
```

**主循环**（伪码）：

```
unknown_streak = 0
for n in 1..max_iterations:
    yield RoundStart(n)
    collector = StreamCollector()
    try:
        async for ev in provider.stream(conv.messages, system=system, tools=tools):
            if out := collector.feed(ev): yield out
    except ProviderError as e:
        yield AgentError(str(e)); yield AgentDone("error"); return
    except CancelledError:
        yield AgentDone("cancelled"); return      # 流中取消：历史无悬空
    if not collector.done:  # 流异常结束（无 Done）
        yield AgentError("流未正常结束"); yield AgentDone("error"); return
    conv.add_assistant(collector.text, collector.calls)
    if not collector.calls:
        yield AgentDone("completed"); return

    results = []
    try:
        async for out_ev in self._execute(collector.calls):   # 分批执行，产 Start/End
            yield out_ev
            if isinstance(out_ev, ToolCallEnd): results.append(其对应 ToolResultBlock)
    except CancelledError:
        # 已执行的留结果，未执行的补"被用户中断"，保证历史无悬空 tool_use
        补齐 → conv.add_tool_results(按调用序排列的全部 results)
        yield AgentDone("cancelled"); return
    conv.add_tool_results(results)

    if 本轮全部结果为"未知工具"错误: unknown_streak += 1 else 0
    if unknown_streak >= limit: yield AgentDone("unknown_tool"); return
yield AgentDone("max_iterations")
```

### 2.4 分批执行 `_execute(calls) -> AsyncIterator[AgentEvent]`

保序分段：扫 calls，连续 `is_concurrency_safe` 段 gather，非安全调用单独 await。

```python
i = 0
while i < len(calls):
    if safe(calls[i]):
        j = i; while j < len(calls) and safe(calls[j]): j += 1
        seg = calls[i:j]
        for c in seg: yield ToolCallStart(c.id, c.name, c.input)
        results = await asyncio.gather(*(registry.execute(ctx, c.name, c.input) for c in seg))
        for c, r in zip(seg, results): yield ToolCallEnd(...)
        i = j
    else:
        c = calls[i]
        yield ToolCallStart(...)
        r = await registry.execute(ctx, c.name, c.input)
        yield ToolCallEnd(...)
        i += 1
```

"未知工具"判定：`registry.get(c.name) is None` → 直接产 ToolCallEnd(is_error=True, "未知工具") 不走 execute；streak 判定用 `r.is_error and r.content.startswith("未知工具")`。

### 2.5 Plan Mode

- `registry.specs(category: str | None = None)`：category 过滤（`"read"` → 只读工具）
- `run_repl` 持 `plan_mode: bool`；specs 每轮重算（`plan_mode ? read-only : all`）
- system：`base_system + PLAN_SUFFIX`（plan 模式追加"只能使用只读工具，输出分步实施计划，不要修改任何文件"）
- 命令：`/plan` 进入、`/do` 退出；toolbar 追加 `· PLAN`；`/help` 更新
- **decision**：plan 模式下 `run_command` 被过滤后模型若仍调用 → 走"未知工具"兜底回灌（registry 里没有？——注意：specs 过滤只影响**下发列表**，registry 里工具还在，execute 仍能找到！必须堵：plan 模式下 execute 前检查 `tool.category != "read"` → 拒绝结果"计划模式下不允许执行")。实现：ToolContext 加 `allow_categories: frozenset | None`，registry.execute 开头检查。

### 2.6 app.py ask() 重写

```python
async def ask(text):
    conv.add("user", text)
    tools = registry.specs(category="read") if plan_mode else registry.specs()
    agent = AgentLoop(provider, registry, ctx(allow_categories=...), max_iterations=cfg.max_iterations)
    renderer.begin()
    with patch_stdout(), _KeyWatcher(task):   # task 包装整个 agent.run 消费
        async for ev in agent.run(conv, system=..., tools=tools):
            match ev:
                TextOut → renderer.feed(TextDelta(t)); ThinkOut → ThinkingDelta
                ToolCallStart → emit "▸ name(摘要)"
                ToolCallEnd → emit "  ✓ N 行" / "  ✗ 摘要"
                AgentError → emit 红字
                AgentDone → completed 静默；cancelled→"已取消"；其它→warn 提示
    renderer.end()
```

注意：confirm 回调仍由 registry.execute 内部调 `ctx.confirm`（即 session.prompt_async）——执行在 loop 内部 await 中发生，patch_stdout 处于激活态；prompt_async 内嵌 prompt 可正常工作（Phase 2 已验证……待验收 C-12 复核）。

## 3. 错误处理

| 场景 | 行为 |
|------|------|
| 流中 ProviderError | AgentError + AgentDone("error") |
| 工具执行异常 | ToolCallEnd(is_error) + ToolResultBlock(is_error) 回灌，循环继续 |
| 取消（流中） | AgentDone("cancelled")，无悬空 |
| 取消（执行中） | 补齐中断结果 + AgentDone("cancelled") |
| 达上限 | AgentDone("max_iterations") + TUI 警告 |
| plan 模式调非读工具 | ToolResult("计划模式下不允许执行 write/execute 工具", is_error) |

## 4. 测试策略（FakeProvider 驱动）

```python
class FakeProvider(Provider):
    """按剧本产出事件：scripts = [[ev...], [ev...], ...]，每次 stream 弹下一轮。"""
```

用例：两轮收工（含 history 断言）/ 达到上限 / unknown 连击 / 流中取消 / 执行中取消补结果 / 分批并发顺序（sleep 记时序）/ plan 过滤。

## 5. 实现顺序

T1 events+collector → T2 loop+停止条件 → T3 分批执行 → T4 接线+plan/do+config → T5 验收
