# MewCode · Phase 7 需求规格（Spec）—— 上下文管理（两层压缩）

## 1. 背景与目标

长任务中对话历史单调增长，工具结果是大头（单次 run_command/read_file 可达数万字节）。token 预算有限，溢出即瘫痪。

本阶段实现两层压缩：**轻量预防**（单条工具结果超阈值→存盘留预览）+ **重量兜底**（逼近窗口→LLM 结构化摘要旧消息）。目标：有限预算内长时间干活不瘫。

## 2. 核心设计前提（不可妥协）

- **`conversation` 历史永不修改**：`conv.messages` 存原文；每轮发请求前遍历历史、套用替换决策、生成视图送 API
- **决策冻结**（`ContentReplacementState`）：

```
seen_ids:     已评估过的 tool_use_id（保留或替换都算）
replacements: id → 冻结的预览字符串（同对象复用）
```

| 子项 | 规则 |
|------|------|
| a | 账本只在第 1 层对该 id 完成决策后写入 |
| b | 落盘失败的 id 不进 seen_ids/replacements，下轮重新评估 |
| c | 同一 id 同轮最多评估一次；已 seen 的项跳过聚合判定（不重复占预算） |
| d | 入 seen_ids 后双向冻结：保留永不翻转、替换的 id 每轮用同一 str 对象 |

**动机**：Prompt Cache 是前缀语义——上一轮与本轮请求前缀逐字节一致才命中。决策漂移 = 前缀抖动 = 每轮重新处理几万 token。冻结让前缀只在"真正新增一次替换"时变化一次。

## 3. 范围

**做**：

- Token 估算：锚定上次 API usage + 增量按字符估算（不引入精确 tokenizer）
- 第一层：单块/消息聚合阈值 → 存盘 `.mewcode/tool-results/{id}.txt` + 冻结预览
- 第二层：近窗口 → LLM 摘要旧消息段，近期原文保留
- 边界消息：压缩后提示模型重新读文件、勿脑补
- `/compact` 手动触发；摘要连挂 3 次熔断
- 新 AgentEvent `Compacted`，TUI 显示压缩动作

**不做**：精确 tokenizer、摘要策略 ML 优化、会话持久化/恢复（`conv` 仍是内存态）、跨会话记忆。

## 4. 功能需求

### FR-1 Token 估算（`estimate.py`）

```
est_total = anchor_tokens + Σ est(锚点之后的新消息)
est(text) ≈ len(text) / 3        # 中英混合保守值
anchor    = 上次 API 响应的 prompt 总 token
```

- 锚点取协议对应字段：anthropic = `input_tokens + cache_read_input_tokens + cache_creation_input_tokens`；openai = `input_tokens`（已含 cached 子集，不可重复加）
- 锚点记录覆盖的消息数 `anchor_len`；新增消息逐条 `est` 累加
- 无锚点时（首轮/摘要后）全量字符估算
- **估算对象一律为视图**：`needs_compact`、激活门、增量累加都按视图内容算（冻结块计预览长度，非原长）——est 的含义是"下个请求实际会发多少"
- **摘要重建后锚点作废**：`anchor=None` 退回全量估算，直到下一次 `observe_usage` 再锚定（旧锚点的 anchor_len 与新历史条数无对应关系，不复用）
- 阈值可配置：`context_window`（默认 200000）；触发线 = `context_window − max_tokens − margin`

### FR-2 第一层·轻量预防（`offload.py`）

- 入口：`before_request(conv) → view: list[Message]`，每轮 stream 前执行
- **激活门**：`est_total < context_window × 0.5` 直接返回原文视图（无压力不动历史，保 openai 前缀缓存）
- 扫描对象：历史中的 `ToolResultBlock`；**最近 2 条含工具结果的消息豁免**（本轮刚产出，模型还没看过全量）
- 判定（仅对 `id ∉ seen_ids` 的新块）：
  - 单块 content `est > OFFLOAD_SINGLE`（≈5K tok / 20KB）→ 替换
  - 否则该块"保留"→ 记 seen
  - 单条消息内可见块合计 `est > OFFLOAD_TOTAL`（≈10K tok / 40KB）→ 对未冻结块按大小降序逐个替换直至达标（已 seen 的块跳过，不计入预算——F5-c）
- 替换动作：先 `write_text` 存盘成功 → 再入账本（seen + replacements）；失败两边都不记
- 视图组装：`replacements` 中 id 的块 → `ToolResultBlock(id, frozen_preview, is_error)`，其余原样透传
- 预览串（生成一次即冻结）：

```
{content[:200]}…（已存盘 .mewcode/tool-results/{id}.txt，需要全文请 read_file）
```

### FR-3 第二层·重量兜底（`summarize.py`）

- 触发：`est_total ≥ context_window − max_tokens − margin`；auto margin=13K、manual=3K
- **分割点**：从尾部往回取，保留 `≥5 条` 且 `≥10K token` 的近期原文；更早的整段进摘要
- **配对保护**：分割索引不得切断 tool_use ↔ tool_result 配对——若保留段首条消息含 ToolResultBlock，继续向前扩，把对应的 assistant(ToolUse) 消息也纳入保留段（孤悬 tool_result 会直接导致 API 400）
- 摘要调用：`provider.stream(渲染文本, system=摘要prompt, tools=[])` 收集文本
  - 摘要 system prompt 明令：**禁止调用任何工具**；先写 `<analysis>` 草稿再写 `<summary>` 正式稿，草稿用完即弃
  - 固定六段结构：背景与目标 / 关键决策与约定 / 重要发现 / 已完成事项 / 未完成事项 / 相关文件与代码位置
  - 只提取 `<summary>...</summary>` 内文；无标签则取全文兜底
- 被摘要段渲染：role + text + 工具名 + 结果摘录，逐消息文本化；总渲染量 cap 150K 字符（超额时头尾各留一半、中间 `…[省略 N 字符]…`）
- **存盘标记**：渲染时若某 ToolResultBlock 的 id 在 `replacements` 中，原文前加 `[注：该结果全文已存盘至 .mewcode/tool-results/{id}.txt]`——让摘要模型能把路径收进"相关文件与代码位置"段
- **历史重建**（本层是唯一允许改写 conv 的操作）：

```
新历史 = [压缩消息(user,<system-reminder>摘要+边界语+存盘清单),
          文件恢复消息(user,<system-reminder>,可选),
          保留的近期消息…]
压缩消息 = "<system-reminder>\n上下文已压缩。早前对话摘要：\n{summary}\n
           边界：需文件细节请 read_file 重读，勿凭摘要脑补。\n
           早前工具结果全文存盘：\n{仍存活的 tool-results 路径列表}\n</system-reminder>"
```

- 存盘清单 = 被摘要段内 `replacements` 的 id → `.mewcode/tool-results/{id}.txt`，逐行列出；清单为空则不追加该段

- **重新附加**（摘要之外的恢复项，跟在压缩消息后）：

  | 项 | 规则 |
  |----|------|
  | 最近访问的文件 | 从 conv 扫 `read_file` 调用的 path，按最近顺序去重取 ≤5 个；压缩时**重新读盘取当前内容**（不恢复旧快照——文件可能已被改），每个截断 ~5K token（est 15K 字符）；读不到跳过 |
  | Skill 定义 | 本阶段无 Skill 系统，插槽预留 |
  | 工具列表 | 无需处理——tools 是每轮请求参数，独立于历史，摘要后自动照常携带 |

  文件恢复消息格式（单条 user 消息，`<system-reminder>` 包裹）：

  ```
  <system-reminder>
  上下文已压缩，以下为压缩前最近读取的文件当前内容：
  === {path1} ===
  {内容，超长截断}
  === {path2} ===
  …
  </system-reminder>
  ```

- **账本重置**：被摘要掉的 id 从 `seen_ids`/`replacements` 移除（其消息已不存在，账本对应项清理）；保留段的账本不动

### FR-4 熔断与迟滞

- 摘要调用（LLM 侧）连续失败 3 次 → `breaker_open`：auto 压缩关闭，发一次警告事件
- 成功一次即复位计数；`/compact` 手动触发绕过熔断但仍计失败数
- **迟滞保护**：记录上次压缩时的消息数 `last_compact_len`；`len(messages) − last_compact_len < 5` 且 est 仍超阈值 → 不再自动压缩（摘要成功但没腾够空间的病态场景防循环烧钱），每轮只发一次警告事件

### FR-5 手动触发

- `/compact` 斜杠命令：输入态立即执行；先跑一遍 `apply_view`（L1 冻结+存盘），再按 `margin=3000` 触发第二层；绕过熔断；完成输出 `已压缩：x 条消息 → 摘要 + y 条保留`

### FR-5b 被动兜底（估算误差的安全网）

- `provider.stream` 抛 `ProviderError` 且消息含 `context`/`prompt_too_long`/`too_long`/`maximum` → 不 yield AgentError，强制 `compact(manual=True)` 后重试本轮 stream **一次**
- 重试再失败 → 正常 AgentError 结束（估算误差兜底只救一次，不循环）
- 该路径同样计摘要失败数（走统一 breaker）

### FR-5c 紧急降级（snip，非 LLM 兜底）

触发链：`needs_compact` 成立 → 先试正常摘要 → **breaker 已开 或 本次摘要失败** → 降级 `snip`

- `snip(conv)`：从头逐条丢弃最旧消息（同一套尾部 ≥5 条/≥10K 保留规则 + tool_use/result 配对保护），直到 `est < context_window − max_tokens − AUTO_MARGIN` 或只剩尾部
- 头部插边界消息：`<system-reminder>早前 N 条消息因上下文不足被直接移除（未生成摘要）。</system-reminder>`——如实告知模型，不冒充摘要
- 纯机械操作不调 LLM，永不失败 → 真正的最后一道（摘要熔断时会话仍不死）
- 被丢弃的 id 同步移出 `seen_ids`/`replacements`（同 FR-3 账本清理）
- 紧急降级也发 `Compacted(kind="snip")` 事件，TUI 显示 `· 压缩: 丢弃 N 条旧消息`

### FR-6 接线

- `AgentLoop` 新增可选 `compactor`；每轮 `RoundStart` 后 stream 前：
  1. `view = compactor.apply_view(conv)`（含第一层判定+存盘）
  2. `needs_compact` 在**视图估算**上判（替换后的大块已是预览，轻层先跑能真实减压、可能直接避免摘要）
  3. 需摘要 → `await compactor.compact(conv)` → 重新 `apply_view`
  4. `provider.stream(view + reminder, ...)`——**reminder 拼接在视图之后**，不污染 conv

层间交接约定：

| 交接点 | 约定 |
|--------|------|
| 账本悬空 | 被摘要段包含的 id 从 seen_ids/replacements 移除（FR-3） |
| 锚点作废 | 摘要重建后 anchor=None，全量估算到下次 usage 再锚定（FR-1） |
| 摘要输入 | 渲染的是 **conv 原文**（非视图）——被存盘结果的全文喂给摘要模型，摘要质量不吃预览折扣；这也是视图模型的红利 |
| 存盘续命 | 被摘要段的存盘文件不删；渲染打标 + 边界消息附路径清单，恢复路径不因摘要断链 |
- 每轮 `UsageOut` → `compactor.observe_usage(usage)`
- 压缩动作发 `Compacted(kind: "offload"|"summary", detail)` 事件，TUI 显示 `  · 压缩: 存盘 N 块` / `  · 压缩: 摘要 K→1 + 保留 M`

### FR-7 配置

- `config.context_window: int = 200000`，非法值 ConfigError
- `.gitignore` 加 `.mewcode/tool-results/`

## 5. 非功能需求

- compaction/ 层零 TUI 依赖；摘要调用走 provider 复用现有 stream 链路
- 存盘文件 UTF-8、文件名直接用 `tool_use_id`（合法文件名字符集）
- 视图组装是纯函数：同 (conv, state) 输出逐字节一致
- 账本/视图线程无关（单事件循环，无锁）

## 6. 关键决策记录

| 决策 | 结论 | 理由 |
|------|------|------|
| 历史不可变+视图模型 | 对齐 Claude Code microcompact | 原文留给摘要层/调试/未来持久化；冻结前提成立 |
| 决策冻结双向 | "保留"和"替换"都不可翻转 | 前缀逐字节稳定；激活门(50%)让首次评估多发生在有压力时，冻结代价趋零 |
| 激活门 50% | 低压力不评估不动历史 | openai 自动前缀缓存保活；无压力期免费吃缓存 |
| 摘要整段替换 | 不做"摘要+部分原文"混合 | 简单可预测；10K/5 条尾部原文保衔接 |
| 摘要唯一可改 conv | 第一层永不改 conv | 分层职责清晰：轻层纯视图、重层才重建历史 |
| reminder 拼在视图后 | _with_reminder 作用于 view 而非 conv | reminder 每次生成，不该进冻结评估 |
| 摘要 prompt 禁工具 | stream(tools=[]) + prompt 双保险 | 摘要调用是纯文本任务，防模型幻觉调工具 |
| 账本项随摘要清理 | 被摘要的 id 移出 seen/replacements | 消息已消失，留着账本项只会越攒越大 |

## 7. 接口草案

```python
class ContentReplacementState:
    seen_ids: set[str]
    replacements: dict[str, str]

class Compactor:
    def __init__(self, provider, cwd, context_window=200_000,
                 max_tokens=8192, protocol="anthropic"): ...
    def observe_usage(self, usage: dict) -> None
    def apply_view(self, conv: Conversation) -> list[Message]   # 第一层+视图
    def needs_compact(self, manual=False) -> bool
    async def summarize(self, conv, manual=False) -> bool        # 第二层
```
