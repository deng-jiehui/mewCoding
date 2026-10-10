# MewCode · Phase 7 任务清单（Task）

> 按 [plan.md](plan.md) 拆解。每任务：写测试 → 实现 → 跑验证 → 提交。

## T1 估算 + 轻层（estimate + offload + 视图）

**文件**：`compaction/{estimate,offload}.py`、`conversation.py`、`tests/test_compaction_offload.py`

- `TokenEstimator`：锚点公式（anthropic 三键求和 / openai 单键）、增量估算、`needs_compact(margin)`
- `ContentReplacementState` + `Offloader.apply_view`：
  - 50% 激活门
  - 尾部 2 条含工具结果消息豁免
  - 单块 >20KB → 存盘+冻结；消息聚合 >40KB → 降序替换
  - 先写盘后入账本；失败双不记
- `Conversation.replace_range`（T2 用，先留接口）

**测试要点**：

```python
# est：anchor=None 全量；锚后增量；anthropic/openai usage 公式
# 冻结：替换后第 2 轮 apply_view → replacements[id] 同一 str 对象复用
# 保留冻结：首轮判定保留 → 第 2 轮加压 → 仍保留（永不翻转）
# 落盘失败：monkeypatch Path.write_text 抛错 → 不进 seen/replacements
# 激活门：est<50% → 视图逐字节等于原文且账本空
# 豁免：末尾 2 条含工具结果消息不参与替换
# 聚合：3 块各 15KB（单块不超限）合计 45KB → 最大先替换直至 <40KB
```

**验证**：`pytest tests/test_compaction_offload.py` 全绿。

---

## T2 重层（summarize + 熔断 + 重建）

**文件**：`compaction/summarize.py`、`tests/test_compaction_summarize.py`

- `split_point`：尾部 ≥5 条且 ≥10K est token + **配对保护**（保留段首条含 ToolResultBlock 则前移）→ 切分索引
- `recent_files`：被摘要段内 read_file path 提取（≤5、去重、按最近序），压缩时重读当前内容、每文件截 5K tok
- `summarize(provider, conv)`：渲染旧段 → `provider.stream(tools=[])` → 提取 `<summary>` → `conv.replace_range` 重建为 `[压缩消息]+保留段`
- 渲染：role+text+工具名+结果摘录；150K cap 头尾保留
- CircuitBreaker：连挂 3 次开闸；成功复位
- 迟滞保护：`last_compact_len`；新增 <5 条且仍超阈值 → 不再 auto 压缩
- 被动兜底：ProviderError 含 context/too_long → 强制 compact 重试一次
- `snip` 降级：breaker 开/摘要失败时逐条丢最旧消息（配对保护），头部插"已移除未摘要"边界消息；被丢 id 清账本
- `off.forget(被摘要id)` 账本清理 + 锚点重置

**测试要点**：

```python
# split_point：短历史全部保留（不切）；长历史切在 ≥5msg/≥10K 处；
#   保留段首条是 ToolResultBlock → 前移包含其 assistant(ToolUse) 消息
# recent_files：被摘要段含 3 次 read_file → 恢复消息含 3 个文件当前内容；
#   文件已删 → 跳过；超 5K tok → 截断
# FakeProvider 输出 <analysis>x</analysis><summary>S</summary> → 摘要=S
# 无标签输出 → 全文兜底为摘要
# 熔断：连续 3 次 provider 抛错 → breaker_open，第 4 次不调用直接返回 False
# 迟滞：压缩成功后历史未增长（<5 新消息）且仍超阈值 → 不再自动压缩
# 被动兜底：FakeProvider 先抛 prompt_too_long → compact 触发后重试成功
# snip：breaker 开 + 超阈值 → 最旧消息被丢、头插边界消息、尾部原文在、账本清
# 重建：conv 首消息是 <system-reminder> 压缩消息，尾部原文保留
# 账本：被摘要段的 seen/replacements 清理；保留段的项仍在
```

**验证**：`pytest tests/test_compaction_summarize.py` 全绿。

---

## T3 接线（loop + /compact + cli + config）

**文件**：`compaction/__init__.py`（Compactor）、`events.py`、`loop.py`、`app.py`、`cli.py`、`config.py`、`.gitignore`、`config.example.yaml`、`tests/test_compaction_loop.py`

- `Compacted` 事件 + TUI `  · 压缩: …` 渲染
- loop：每轮 stream 前 `view = compactor.apply_view(conv)`；`needs_compact` → `await compact` 后重取 view；`_with_reminder` 作用于视图
- `UsageOut` → `observe_usage`
- `/compact` 手动触发（margin 3K、绕过熔断）
- `config.context_window` + cli 装配 + gitignore

**测试要点**：

```python
# FakeProvider + Compactor 注入：stream 收到的消息是视图（冻结块被替换）
# conv 原件不变（原文仍在历史中）
# 摘要后锚点重置：下一轮 estimate 从 0 增量重算
# /compact 触发 compact(manual=True)
```

**验证**：`pytest` 全量绿 + 手动 smoke。

---

## T4 端到端验收

- 手动场景按 checklist 逐项过
- 重点：真实长任务跑多轮 → 观察 `· 压缩:` 事件行；`/compact` 立即压缩；`.mewcode/tool-results/*.txt` 落盘可查
- 更新 task/checklist，最终提交

---

## 进度追踪

| 任务 | 状态 |
|------|------|
| T1 估算+轻层 | ✅ `a2f4f69` |
| T2 重层+熔断 | ✅ `4f3682d` |
| T3 接线 | ✅ `4255a89` |
| T4 端到端验收 | ✅ 手动验收通过 |
