# MewCode · Phase 2 任务清单（Task）

> 按 [plan.md](plan.md) 拆解。每任务：写测试（如有）→ 实现 → 跑验证 → 提交。

## T1 消息模型与事件扩展

**文件**：`src/mewcode/providers/base.py`（改）

**要点**：按 plan §3.1 加 `TextBlock`/`ToolUseBlock`/`ToolResultBlock`/`ContentBlock`、`ToolCallDone` 事件、`ToolSpec`；`Message.content: str | list[ContentBlock]`；`stream()` 签名加 `tools` 参数。

**验证**：现有 36 测试仍全绿（str content 兼容）；`python -c "from mewcode.providers.base import ToolUseBlock, ToolCallDone, ToolSpec"`。

---

## T2 双后端：payload 翻译 + 流式 tool_use 解析

**文件**：`src/mewcode/providers/anthropic.py`、`src/mewcode/providers/openai.py`（改）、`tests/test_anthropic_tools.py`、`tests/test_openai_tools.py`（新）

**Anthropic 测试要点**：

```python
# 工具调用块碎片回放：partial_json 分两片到达
'event: content_block_start\ndata: {"type":"content_block_start","index":0,'
'"content_block":{"type":"tool_use","id":"tu_1","name":"read_file"}}\n\n'
'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,'
'"delta":{"type":"input_json_delta","partial_json":"{\\"path\\":"}}\n\n'
'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,'
'"delta":{"type":"input_json_delta","partial_json":"\\"a.py\\"}"}}\n\n'
'event: content_block_stop\ndata: {"type":"content_block_stop","index":0}\n\n'
# → 期望 ToolCallDone("tu_1", "read_file", {"path": "a.py"})
```

- 断言请求体 `tools=[{name, description, input_schema}]`（仅传了 tools 参数时）
- 序列化：`Message("assistant", [TextBlock("看"), ToolUseBlock("tu_1","read_file",{"path":"a"})])` → content blocks 数组；`Message("user", [ToolResultBlock("tu_1","ok")])` → tool_result block

**OpenAI 测试要点**：

- `delta.tool_calls=[{"index":0,"id":"c1","function":{"name":"read_file","arguments":"{\"pa"}}]` + 续片 `"th\":\"a\"}"` → `ToolCallDone("c1","read_file",{"path":"a"})`
- 请求体 `tools=[{type:"function",function:{...}}]`
- 序列化：assistant 含 ToolUseBlock → `tool_calls` 数组（`arguments` 是 JSON 字符串）；ToolResultBlock → 展开 `{"role":"tool","tool_call_id":"c1","content":...}`

**验证**：`pytest tests/test_anthropic_tools.py tests/test_openai_tools.py` 全绿。

---

## T3 工具基类 + Registry

**文件**：`src/mewcode/tools/base.py`、`src/mewcode/tools/registry.py`、`src/mewcode/tools/__init__.py`、`tests/test_registry.py`

**Produces**：`Tool`、`ToolResult`、`ToolContext`、`ToolSpec`（复用 base 的）、`ToolRegistry`、`truncate()`、`default_registry()`

**测试要点**：

- `execute`：正常返回 / 未知名 is_error / 缺必填参数 is_error（消息含字段名）/ run 抛异常 is_error / `wait_for` 超时 is_error
- `requires_confirmation` 工具：confirm 返 False → `用户拒绝` is_error；True → 执行
- `truncate`：>2000 行或 >30KB 截断且带标注文本
- `specs()` 产出 `[ToolSpec(name, description, parameters)]`

**验证**：`pytest tests/test_registry.py` 全绿。

---

## T4 文件三件套

**文件**：`src/mewcode/tools/file_tools.py`、`tests/test_tools_files.py`

**测试要点**（tmp_path 造文件）：

- read：带行号输出；`offset`/`limit` 窗口；不存在 → is_error；二进制（含 `\x00`）→ is_error
- write：写入成功返回字节数；自动建父目录；覆写生效
- edit：唯一匹配替换并写回；0 匹配 → "未找到原文"；3 匹配 → "匹配 3 处"；old==new → 提示无变化

**验证**：`pytest tests/test_tools_files.py` 全绿。

---

## T5 run_command

**文件**：`src/mewcode/tools/command.py`、`tests/test_tools_command.py`

**要点**：`requires_confirmation=True`，`confirm_text` 返回命令串；`asyncio.create_subprocess_shell`（Windows `cmd /c`、POSIX `sh -c`）；`cwd=ctx.cwd`；`timeout` 参数默认 60s，超时 `kill` → is_error；输出 `exit_code + stdout + stderr` 结构文本。

**测试**：`echo`（或 Windows 等价）成功输出；`exit 3` → 结果含 exit code 3 且 is_error；超时命令 → is_error。

**验证**：`pytest tests/test_tools_command.py` 全绿（注意测试内命令跨平台：用 `sys.executable -c` 造）。

---

## T6 find_files + search_code

**文件**：`src/mewcode/tools/search.py`、`tests/test_tools_search.py`

**测试要点**（tmp_path 建目录树含 .git/node_modules 干扰项）：

- find：`*.py`、`**/*.py` 递归、`.git` 内文件被排除、结果相对路径
- search：正则命中输出 `rel/path:行号: 内容`；`include="*.py"` 过滤；非法正则 → is_error；二进制文件跳过；排除目录生效

**验证**：`pytest tests/test_tools_search.py` 全绿。

---

## T7 app 接线：单轮工具闭环

**文件**：`src/mewcode/tui/app.py`（改）、`src/mewcode/conversation.py`（改）、`src/mewcode/cli.py`（改：构造 registry + ToolContext + confirm 回调）

**要点**（plan §3.8）：

- `conversation.add_assistant(text, tool_calls)` / `add_tool_results(results)`
- `cli` 里 `registry = default_registry()`；`ctx = ToolContext(cwd=Path.cwd(), confirm=...)`；confirm 实现用 `session.prompt_async`（需要把 session 传入或闭包引用）
- ask()：第一轮 stream 收 calls → `▸ name(arg摘要)` 状态行 → 逐个 execute → `✓/✗` 行 → `add_tool_results` → 第二轮 stream 渲染正文 → 若再有 ToolCallDone → `emit_line("（检测到连环调用，Phase 3 支持）", "dim")`
- assistant 入历史：第一轮 text + calls（Done 后才入）
- `_KeyWatcher` 复用：执行阶段 Ctrl+C 取消当前 execute（registry.execute 是可 await 的 → 外层同样 task+cancel）

**验证**：`pytest` 全绿 + 手动：`mewcode` 里问"读一下 config.example.yaml"看完整闭环。

---

## T8 端到端验收

- 真实 API 各后端跑一次：`读文件` / `搜代码` / `edit_file 改错→重试` / `run_command y 与 n` / 截断
- 按 [checklist.md](checklist.md) 逐项勾选

---

## 进度追踪

| 任务 | 状态 |
|------|------|
| T1 消息模型扩展 | ☑ `1592dcc` |
| T2 双后端翻译+流解析 | ☑ `fe30fd5` |
| T3 工具基类+Registry | ☑ `9eba352` |
| T4 文件三件套 | ☑ `6692830` |
| T5 run_command | ☑ `b965a7e` |
| T6 find/search | ☑ `8af30ab` |
| T7 app 接线 | ☑ `f4f5fae` |
| T8 端到端验收 | ☑ 手动验收通过 |
