# MewCode · Phase 4 实现方案（Plan）—— 结构化系统提示与 Prompt Caching

> 对应 [spec.md](spec.md)。本文件给出模块划分、接口签名与改动点；步骤见 [task.md](task.md)。

## 1. 架构变化

```
新增 src/mewcode/sysprompt/
├── __init__.py      # re-export
├── modules.py       # PromptModule + 七个固定模块 + 可选模块常量
├── env.py           # build_env_block() 环境信息
├── composer.py      # build_system() → list[SystemBlock]
└── reminders.py     # ReminderBlock 序列化约定 + PlanModeReminder

改动：
providers/base.py      # +SystemBlock、+ReminderBlock；stream(system) 参数升级
providers/anthropic.py # system blocks + tools 的 cache_control 序列化
providers/openai.py    # blocks 拍平为单 system 消息；ReminderBlock → 文本
agent/loop.py          # 每轮 stream 前注入 reminder（拼进末条 user 消息）
tools/*.py             # description 强化关键规则
config.py              # +cache_prompt: bool = True
tui/app.py             # /plan 改走 reminder；每轮 dim 用量行
prompt.py              # SYSTEM_PROMPT 弃用（保留常量兼容，composer 接管）
```

## 2. 接口设计

### 2.1 数据结构（providers/base.py）

```python
@dataclass(frozen=True)
class SystemBlock:
    text: str
    cache: bool = False  # anthropic 序列化时据此打 ephemeral 断点

@dataclass(frozen=True)
class ReminderBlock(ContentBlock):
    """system-reminder：系统补充指令，经消息通道注入。"""
    text: str
```

`Provider.stream` 签名不变形（`system: str | list[SystemBlock]`），str 入参由各 provider 归一化为 `[SystemBlock(str, cache=False)]`。

### 2.2 模块拼装（sysprompt/composer.py）

```python
@dataclass(frozen=True)
class PromptModule:
    key: str          # 模块标识
    text: str         # 模块正文
    cache: bool       # 是否走缓存通道

def build_system(config, *, extra_modules=(), env=None) -> list[SystemBlock]:
    """固定七模块 → env 块 → 可选模块；env 可选注入便于测试。
    可选模块按传入顺序排在 env 之后；全部不缓存（内容可变）。"""
```

七个固定模块为 modules.py 中的常量（`MOD_IDENTITY` 等），`cache=True`；env 块 `cache=False`；`config.system_prompt` 存在时追加为"自定义指令"模块（`cache=False`）。

**断点落位**：不用逐块打——anthropic 前缀缓存只需在稳定段末尾设一个断点。composer 输出时把模块 1–7 视为一个稳定段：实现上给**第 7 个模块**打 `cache=True` 即可？——错。`cache_control` 是"把截至本块的内容缓存"，逐块打会消耗断点额度。正确做法：所有稳定模块都标 `cache=True`，但序列化时**只在最后一个 cache=True 的块**上落 `cache_control`（provider 侧处理：找到最后一个带 cache 标记的块打断点，其余忽略标记）。这样模块边界与断点解耦。

### 2.3 env 块（sysprompt/env.py）

```python
def build_env_block(cwd: Path, config) -> str:
    """环境信息文本（每轮重新生成）：
    # 环境
    工作目录: ...
    平台: Windows-11 / darwin ...
    Python: 3.10.x
    日期: 2025-xx-xx
    后端: anthropic · claude-sonnet-4-5
    """
```

### 2.4 anthropic 序列化

```python
# system 参数：
blocks = normalize(system)  # str → [SystemBlock(str)]
payload["system"] = [{"type": "text", "text": b.text} for b in blocks]
if config.cache_prompt:
    最后一个 cache=True 块加 "cache_control": {"type": "ephemeral"}
# tools：
payload["tools"] = [...specs]
if config.cache_prompt and payload["tools"]:
    payload["tools"][-1]["cache_control"] = {"type": "ephemeral"}
```

`config` 是否传进 provider：provider 构造时已有 config（factory 传入）。缓存开关放 provider 实例上（构造时从 config 取），`stream` 不带 config 参数。

### 2.5 Reminder 注入（agent/loop.py）

```python
class ReminderPolicy(Protocol):
    def reminder_for(self, round_in_session: int) -> str | None: ...

# run() 内，每轮 stream 前：
msgs = conv.messages
if self._reminder and (r := self._reminder.reminder_for(round_idx)):
    last = msgs[-1]
    assert last.role == "user"  # 循环语义保证（user 提问 或 tool_results）
    msgs = msgs[:-1] + [Message("user", [*as_blocks(last.content), ReminderBlock(r)])]
async for ev in self._provider.stream(msgs, system=system, tools=tools):
```

注意：拼的是**副本**，不写回 conv——reminder 是每轮临时指令，进历史会膨胀且错位。

`AgentLoop.__init__` 增加 `reminder: ReminderPolicy | None = None`。轮次语义：每次 `run()` 内 `round_idx` 从 1 起，对应"本会话内 Agent 第 N 轮"。Plan Mode 的"进入起算轮次"由 app 侧 policy 持有计数器实现。

### 2.6 PlanModeReminder（sysprompt/reminders.py）

```python
REMINDER_FULL_EVERY = 5

class PlanModeReminder:
    def __init__(self): self._round = 0
    def reminder_for(self, _round_in_session: int) -> str | None:
        self._round += 1
        if self._round == 1 or self._round % REMINDER_FULL_EVERY == 0:
            return PLAN_FULL  # 完整指令
        return PLAN_BRIEF     # "PLAN MODE 生效中：仅只读工具，输出计划不执行"
```

跨 `run()` 调用计轮次：policy 实例在 app 层随 `/plan` 创建、`/do` 时置 None——每次 AgentLoop.run 新建但 policy 复用，`round_in_session` 参数保留给"每次提问内重置"的调度需求（PlanModeReminder 内部用自己的计数器）。

### 2.7 序列化 ReminderBlock

- anthropic：content block → `{type:"text", text:"<system-reminder>\n...\n</system-reminder>"}`
- openai：user 消息 content 字符串中追加同标签文本段

`add_tool_results` 产生的 user 消息是 ToolResultBlock 列表——末条 user 消息 content 可能是 `list[ToolResultBlock]`，`as_blocks` 需兼容 `str | list` 两种形态。

### 2.8 usage 归一化 + TUI 用量行

Provider 在构造 `Done` 时把 usage 归一化为统一键：

```python
# anthropic（原生键直传）
{"input_tokens", "output_tokens",
 "cache_creation_input_tokens", "cache_read_input_tokens"}

# openai 映射
prompt_tokens                          → input_tokens
completion_tokens                      → output_tokens
prompt_tokens_details.cached_tokens    → cache_read_input_tokens
```

归一化放各 provider 的 Done 构造处（anthropic 补透缓存键、openai 做映射），`Done.usage` 上游消费者只见统一键：

```python
elif isinstance(ev, UsageOut):
    u = ev.usage or {}
    parts = [f"in {_fmt(u['input_tokens'])}", f"out {u['output_tokens']}"]
    if u.get("cache_read_input_tokens"):  parts.append(f"cache_read {_fmt(...)}")
    if u.get("cache_creation_input_tokens"): parts.append(f"cache_write {_fmt(...)}")
    emit_line("  · " + " · ".join(parts), "dim")
```

`_fmt`：≥1000 → `12.3k`。openai 无 cache_write 概念，缺省省略。

### 2.9 工具 description 强化（tools/*.py）

| 工具 | description 追加规则 |
|------|----------------------|
| read_file | "读取文件内容首选此工具，不要用 run_command 执行 cat/type" |
| write_file | "整体重写；局部修改用 edit_file" |
| edit_file | "调用前必须先 read_file 该文件；old_string 需唯一匹配" |
| run_command | "仅用于构建/测试/脚本等专用工具无法完成的操作；读文件搜代码勿用" |
| find_files | "按 glob 找文件首选此工具，不要用 run_command ls/dir/find" |
| search_code | "搜代码内容首选此工具，不要用 run_command grep/findstr" |

## 3. 测试策略

- composer：模块顺序断言、env 块位置、可选模块追加、cache 标记正确性
- anthropic 序列化（MockTransport 已有基建）：payload.system 结构、断点只落在稳定段末尾与 tools 末尾、`cache_prompt=false` 无断点、str system 兼容
- openai：blocks 拍平单 system、ReminderBlock → 文本
- reminder 注入：FakeProvider 断言收到的 messages 末条 user 含 `<system-reminder>`；conv.messages 原件未被污染（长度/内容不变）
- PlanModeReminder：第 1 轮完整、第 2–4 轮精简、第 5 轮完整（REMINDER_FULL_EVERY=5 时）
- usage 行渲染：含/不含缓存字段两种
- 回归：Phase 1–3 全部测试继续通过

## 4. 改动清单

| 文件 | 改动 |
|------|------|
| sysprompt/（新） | 模块/环境/composer/reminder 全部新写 |
| providers/base.py | +SystemBlock +ReminderBlock +normalize 辅助 |
| providers/anthropic.py | system blocks 序列化 + 断点落位 + tools 断点 |
| providers/openai.py | blocks 拍平 + ReminderBlock 文本化 |
| agent/loop.py | +reminder 参数 + 每轮注入逻辑 |
| tools/*.py | description 强化 |
| config.py | +cache_prompt |
| providers/factory.py | 透传 cache_prompt 到 provider 构造 |
| tui/app.py | /plan 走 policy；删 _PLAN_SUFFIX；用量行 |
| prompt.py | SYSTEM_PROMPT 保留兼容（composer 内置模块接管） |
| config.example.yaml | +cache_prompt 注释行 |
| tests/ | +test_sysprompt.py、anthropic/openai 断言扩充、agent loop reminder 用例 |
