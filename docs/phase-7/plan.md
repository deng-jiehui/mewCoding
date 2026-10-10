# MewCode · Phase 7 实施计划（Plan）—— 上下文管理

> 依据 [spec.md](spec.md)。顺序：估算 → 轻层 → 重层 → 接线。

## 1. 文件变更总览

```
src/mewcode/compaction/
├── __init__.py      # Compactor 统一入口 + Compacted 事件 re-export
├── estimate.py      # TokenEstimator（锚定 + 字符增量）
├── offload.py       # ContentReplacementState + 阈值判定 + 视图组装
└── summarize.py     # 摘要 prompt + stream 调用 + CircuitBreaker + 分割点 + snip 降级

src/mewcode/agent/events.py      # +Compacted
src/mewcode/agent/loop.py        # compactor 接线（view 组装位置）
src/mewcode/conversation.py      # +replace_range()（摘要层重建历史用）
src/mewcode/config.py            # +context_window
src/mewcode/tui/app.py           # /compact 命令 + Compacted 渲染
src/mewcode/cli.py               # 装配 Compactor
src/mewcode/providers/base.py    # ReminderBlock 复用，无需改
config.example.yaml              # context_window
.gitignore                       # .mewcode/tool-results/
tests/test_compaction_*.py       # 分层测试
```

## 2. 模块设计

### 2.1 `estimate.py`

```python
CHARS_PER_TOKEN = 3  # 中英混合保守估值

def est_text(s: str) -> int: return max(1, len(s) // CHARS_PER_TOKEN)

class TokenEstimator:
    def __init__(self, protocol, context_window, max_tokens): ...
    anchor_tokens: int | None      # 上次 API 总 prompt tokens
    anchor_len: int                # 锚点覆盖的消息条数
    def observe(self, usage: dict) -> None
    def estimate(self, messages) -> int
    def needs_compact(self, messages, margin) -> bool
```

usage→anchor：
- anthropic：`input_tokens + cache_read_input_tokens + cache_creation_input_tokens`
- openai：`input_tokens`（cached 是其子集）
- 无 usage → anchor=None，全量字符估算

### 2.2 `offload.py`

```python
@dataclass
class ContentReplacementState:
    seen_ids: set[str] = field(default_factory=set)
    replacements: dict[str, str] = field(default_factory=dict)

OFFLOAD_SINGLE = 20_000   # ~5K tok
OFFLOAD_TOTAL  = 40_000   # 单条消息内块合计 ~10K tok
EXEMPT_TAIL    = 2        # 末尾 2 条含工具结果消息豁免
ACTIVATE_RATIO = 0.5      # est < 50% 窗口不评估（保前缀缓存）
STORE_DIR = ".mewcode/tool-results"

class Offloader:
    def __init__(self, cwd): self.state = ContentReplacementState()
    def apply_view(self, conv, est_total, context_window) -> list[Message]:
        # est < 激活线 → 原样视图（不改账本）
        # 逐消息遍历：frozen 替换 / seen 跳过 / 新块阈值判定
        # 判定替换 → 存盘 → 冻结预览入账本（先盘后账，F5-b）
        # 聚合：消息内未冻结块合计超 OFFLOAD_TOTAL → 降序逐个替换
    def forget(self, ids: set[str]) -> None  # 摘要后清理账本
```

### 2.3 `summarize.py`

```python
TAIL_MIN_MSGS = 5
TAIL_TOKENS   = 10_000   # est
RENDER_CAP    = 150_000  # 喂给摘要模型的文本上限
AUTO_MARGIN   = 13_000
MANUAL_MARGIN = 3_000
BREAKER_LIMIT = 3

SUMMARY_SYSTEM = """你是对话压缩器。禁止调用任何工具。
先用 <analysis> 标签写分析草稿（逐段梳理、找要点），
再用 <summary> 标签写正式摘要（中文，六段）：
1. 背景与目标  2. 关键决策与约定  3. 重要发现
4. 已完成事项  5. 未完成事项  6. 相关文件与代码位置"""

class Summarizer:
    failures: int = 0                # 连续失败计数
    breaker_open: bool = False
    last_compact_len: int = 0        # 迟滞保护：上次压缩后消息数
    def split_point(self, messages) -> int      # 从尾部 ≥5 条且 ≥10K tok + 配对保护前移
    def recent_files(self, messages) -> list[Path]  # 被摘要段 read_file path，≤5 去重
    async def summarize(self, provider, conv) -> Message | None:
        # 渲染旧段（replacements 块打存盘标记）→ stream(tools=[]) → 提取 <summary>
        # → 压缩消息 + 文件恢复消息（重新读盘当前内容）→ conv.replace_range 重建
        # 成功 failures=0；异常 failures+=1，≥3 开熔断
```

### 2.4 `__init__.py` Compactor

```python
class Compactor:
    def __init__(self, provider, cwd, context_window, max_tokens, protocol):
        self.est = TokenEstimator(...)
        self.off = Offloader(cwd)
        self.sum = Summarizer()
        self.events: list[Compacted] = []   # 待消费事件队列（loop 拉出 yield）
    def observe_usage(self, usage)
    def apply_view(self, conv) -> list[Message]
    def needs_compact(self, manual=False) -> bool
    async def compact(self, conv, manual=False) -> None
        # summarize → 成功则 off.forget(被摘要块的ids) → 重置锚点
```

事件出口：`compactor.pop_events() -> list[Compacted]`，loop 每轮拉取 yield。

## 3. 现有代码改造点

| 文件 | 改动 |
|------|------|
| `events.py` | `+Compacted(kind, detail)`（frozen dataclass） |
| `conversation.py` | `+replace_range(start, stop, new_msgs)`：摘要层重建历史 |
| `loop.py` | `+compactor=None`；每轮 stream 前 `view = compactor.apply_view(conv)` → needs_compact → `await compact` → 重取 view → reminder 拼在视图上 |
| `config.py` | `+context_window: int = 200000`，≤0 报 ConfigError |
| `app.py` | `/compact` 命令（绕过熔断 manual=True）+ Compacted 渲染 `· 压缩: ...` |
| `cli.py` | 装配 `Compactor(provider, cwd, cfg.context_window, cfg.max_tokens, cfg.protocol)` 传入 AgentLoop |
| `.gitignore` | `.mewcode/tool-results/` |

## 4. 与既有机制的边界

| 既有 | 交互 |
|------|------|
| 权限系统 | 无交集（压缩只动消息表示，不动工具执行） |
| ReminderBlock | 摘要消息用 `<system-reminder>` 标签文本；Plan Mode reminder 拼在**视图**上不进 conv |
| `truncation`（registry） | 存盘前结果已被 30KB 截断——阈值 20KB 只会命中"长结果中段"，正常 |
| 取消 | 摘要调用也在 task 内，Ctrl+C 传播取消，conv 不会处于半重建状态（先攒齐新列表再一次性替换） |

## 5. 测试策略

| 层 | 手法 |
|----|------|
| estimate | 构造 usage 字典断言锚点公式；增量估算单测 |
| offload | 伪 Message/ToolResultBlock；tmp_path 验证存盘文件；冻结语义（决策前后预览 str is 同一对象）；落盘失败不入账（monkeypatch write_text 抛错）；50% 激活门 |
| summarize | FakeProvider 剧本流式输出 `<analysis>…<summary>…`；分割点计数；熔断器 3 连挂；渲染 cap |
| loop 集成 | FakeProvider + 注入 Compactor；断言 stream 收到的是视图不是原文 |
| 回归 | 全部既有测试 |
