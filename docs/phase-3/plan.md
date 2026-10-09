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
├── tools/registry.py   # specs(read_only_only) 过滤 + is_read_only() 判定
├── tools/base.py       # read_only 字段取代 category/is_concurrency_safe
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

保序分段：扫 calls，连续 `is_read_only` 段 gather，非只读调用单独 await。
`registry.is_read_only(name)`：**未知工具返回 False**（按非只读串行处理）。

```python
i = 0
while i < len(calls):
    if registry.is_read_only(calls[i].name):
        j = i; while j < len(calls) and registry.is_read_only(calls[j].name): j += 1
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

### 2.5 Plan Mode（双保险）

- **软约束**：`registry.specs(read_only_only=True)` 只下发 `read_only` 工具 + 计划模式 system 追加"只能使用只读工具，输出分步实施计划，不要修改任何文件"
- **硬约束**：`ToolContext.allow_read_only: bool`；`registry.execute` 检查 `ctx.allow_read_only and not tool.read_only` → 拒绝结果"计划模式下不允许执行非只读工具"。**判定顺序：先未知工具（让模型自我纠正）后权限**。specs 过滤防"正常调用"，硬拦防"凭名字瞎调"
- `run_repl` 持 `plan_mode: bool`；切 `/plan` `/do` 时同时切 specs 过滤与 `ctx.allow_read_only`
- toolbar 追加 `· PLAN`；`/help` 更新
- `read_only` 分类：`read_file`/`find_files`/`search_code` → True；`write_file`/`edit_file`/`run_command` → False

### 2.6 app.py ask() 重写

```python
async def ask(text):
    conv.add("user", text)
    tools = registry.specs(read_only_only=True) if plan_mode else registry.specs()
    agent = AgentLoop(provider, registry, ctx(allow_read_only=...), max_iterations=cfg.max_iterations)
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
| plan 模式调非只读工具 | ToolResult("计划模式下不允许执行非只读工具", is_error) |

## 4. 测试策略（FakeProvider 驱动）

```python
class FakeProvider(Provider):
    """按剧本产出事件：scripts = [[ev...], [ev...], ...]，每次 stream 弹下一轮。"""
```

用例：两轮收工（含 history 断言）/ 达到上限 / unknown 连击 / 流中取消 / 执行中取消补结果 / 分批并发顺序（sleep 记时序）/ plan 过滤。

## 5. 实现顺序

T1 events+collector → T2 loop+停止条件 → T3 分批执行 → T4 接线+plan/do+config → T5 验收
