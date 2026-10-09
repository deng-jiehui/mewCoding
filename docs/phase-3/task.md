# MewCode · Phase 3 任务清单（Task）

> 按 [plan.md](plan.md) 拆解。每任务：写测试 → 实现 → 跑验证 → 提交。

## T1 事件类型 + 双路收集器

**文件**：`src/mewcode/agent/__init__.py`、`src/mewcode/agent/events.py`、`src/mewcode/agent/collector.py`、`tests/test_collector.py`

**Produces**：`AgentEvent` 全家（TextOut/ThinkOut/ToolCallStart/ToolCallEnd/RoundStart/UsageOut/AgentError/AgentDone）、`StopReason`、`StreamCollector`

**测试要点**（test_collector.py）：

```python
c = StreamCollector()
outs = [c.feed(e) for e in [ThinkingDelta("t"), TextDelta("a"), TextDelta("b"),
                            ToolCallDone("id1", "read_file", {"path": "x"}),
                            Done("tool_use", {"in":1})]]
# outs 依次是 ThinkOut/TextOut/TextOut/None/UsageOut
# （ToolCallDone 只入 calls；ToolCallStart 由 _execute 在即将执行时发出）
# collector.parts == ["a","b"]; calls 一条；done=True; usage 保留
```

**验证**：`pytest tests/test_collector.py` 全绿。

---

## T2 AgentLoop 主体 + 停止条件

**文件**：`src/mewcode/agent/loop.py`、`tests/test_agent_loop.py`、`src/mewcode/agent/__init__.py`（re-export）

**Consumes**：T1 collector、providers、registry、Conversation

**测试基建**（放 tests 里）：

```python
class FakeProvider(Provider):
    """按剧本产事件：scripts 是 list[list[StreamEvent]]，每次 stream 弹下一轮；
    记录收到的 messages 供断言。"""
```

**测试要点**：

- 两轮收工：第一轮 `[ToolCallDone...Done]`、第二轮 `[TextDelta...,Done]` → 事件序列正确（RoundStart×2、Start/End、Done(completed)）；conv 历史 = user → assistant(text+calls) → user(tool_results) → assistant(text)
- 纯文本一轮：`AgentDone("completed")`，无工具事件
- 达上限：`max_iterations=2`，剧本每轮都调工具 → `AgentDone("max_iterations")`
- unknown_tool：连续 2 轮全是未知名调用 → `AgentDone("unknown_tool")`（假工具调用名 registry 里没有）
- 流中取消：task.cancel() 在 stream 中间 → `AgentDone("cancelled")`，history 无悬空 tool_use
- 执行中取消：cancel 落在工具执行阶段 → 未执行调用补 `（被用户中断）` is_error 结果入历史 + `AgentDone("cancelled")`
- ProviderError → AgentError + Done("error")
- 流无 Done 结束 → AgentError + Done("error")

**验证**：`pytest tests/test_agent_loop.py` 全绿。

---

## T3 分批执行（只读并发段 / 非只读串行）

**文件**：`src/mewcode/agent/loop.py`（内 `_execute`）、`tests/test_agent_loop.py`（追加用例）

**测试要点**（含时序断言）：

```python
# calls = [ro1, ro2, unsafe, ro3]（ro=read_only 工具，is_read_only 判定走 registry）
# read_only 工具 run 里 sleep 0.2s 并记录完成顺序
# 断言：ro1/ro2 并行（两个几乎同时完成）；unsafe 单独；ro3 最后
# ToolCallEnd 事件顺序 == 调用顺序（不按完成序乱排）
# 未知工具名 → is_read_only False → 串行段 + "未知工具"结果
# 取消发生在并发段 → 全部 call 的结果都齐（执行完的 + 补中断的）
```

**验证**：`pytest tests/test_agent_loop.py` 全绿。

---

## T4 接线：app / cli / config / plan mode

**文件**：`src/mewcode/tui/app.py`（重写 ask）、`src/mewcode/cli.py`（传 registry 已做，不动）、`src/mewcode/config.py`（+`max_iterations`）、`src/mewcode/tools/registry.py`（specs 过滤 + is_read_only + execute 硬拦）、`src/mewcode/tools/base.py`（read_only 替换 category/is_concurrency_safe；ToolContext 加 `allow_read_only`）

**要点**：

- config：`max_iterations: int = 30`，`>0` 校验
- `Tool` 基类：`read_only: bool` 替换 `category`/`is_concurrency_safe`；六个工具：read/find/search→True，write/edit/run→False
- `registry.specs(read_only_only=False)` 过滤；`registry.is_read_only(name)`（未知→False）
- `ToolContext.allow_read_only: bool = False`；execute 判定顺序：未知工具 → `allow_read_only and not tool.read_only` 拒绝 → 参数校验 → confirm → run
- app：`plan_mode` 状态 + `/plan`、`/do` 命令 + toolbar 角标 + `_HELP` 更新；`ctx.allow_read_only` 随模式切换
- ask() 改为消费 `agent.run()` 事件流（plan §2.6 映射表）；删除 Phase 2"连环调用"提示与手写两轮逻辑
- `emit_line` 状态行沿用 phase-2 格式

**验证**：`pytest` 全绿 + 手动 smoke：`读一下 src 目录结构并说这个项目是干嘛的`（应自主多轮：find_files → read 若干文件 → 答复）。

---

## T5 端到端验收

- 两后端各跑一个需要多步的任务（如"找出所有 TODO 注释并汇总"）
- plan 模式：`/plan` → 要求"读代码并给出加日志功能的计划"（应只用读工具）→ `/do` 执行
- 按 [checklist.md](checklist.md) 逐项勾选

---

## 进度追踪

| 任务 | 状态 |
|------|------|
| T1 事件+收集器 | ☑ |
| T2 Loop+停止条件 | ☑ |
| T3 分批执行 | ☑ |
| T4 接线+PlanMode | ☑ |
| T5 端到端验收 | ☑ |
