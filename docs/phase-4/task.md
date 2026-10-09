# MewCode · Phase 4 任务清单（Task）

> 按 [plan.md](plan.md) 拆解。每任务：写测试 → 实现 → 跑验证 → 提交。

## T1 模块定义 + composer

**文件**：`src/mewcode/sysprompt/{__init__,modules,env,composer}.py`、`tests/test_sysprompt.py`

- `PromptModule(key, text, cache)`；七个固定模块常量按 spec 顺序
- `build_env_block(cwd, config)` → 环境信息文本
- `build_system(config, *, extra_modules=(), env=None)` → `list[SystemBlock]`：
  固定模块（cache=True）→ env 块（cache=False）→ extra_modules（cache=False）
- `config.system_prompt` 非空 → 追加为"自定义指令"模块（`cache=False`）

**测试要点**：

```python
blocks = build_system(cfg)
# 顺序：七个固定模块 key 有序；env 在固定模块之后、可选模块之前
# 前 7 块 cache=True，env 及之后 cache=False
# cfg.system_prompt → 末尾出现自定义指令块
# env=None 注入假值 → 文本含假 cwd
```

**验证**：`pytest tests/test_sysprompt.py` 全绿。

---

## T2 providers：结构化 system + cache_control + ReminderBlock

**文件**：`src/mewcode/providers/base.py`、`anthropic.py`、`openai.py`、`factory.py`、`config.py`、`tests/test_providers*.py`（扩充）

- base.py：`SystemBlock`、`ReminderBlock`、`ContentBlock` 联合扩展、`normalize_system(system)` 辅助
- anthropic：
  - `system` → `[{type:"text",text}]` 数组；`cache_prompt` 开时**最后一个 cache=True 块**加 `cache_control`
  - `tools` 非空且 `cache_prompt` 开 → 最后一个 spec 加 `cache_control`
  - ReminderBlock → `{type:"text", text:"<system-reminder>..."}` 
- openai：blocks 拼单 system 消息；ReminderBlock → user 消息文本段
- config：`cache_prompt: bool = True`；factory 透传到 provider

**测试要点**：

- anthropic payload：`system` 为数组、断点只在最后一个稳定块、`cache_prompt=false` 无任何 cache_control、str system 兼容
- openai payload：`system` 为单条字符串消息，含全部模块文本
- ReminderBlock 两后端序列化断言
- `cache_prompt` 缺省 true、`false` 显式关

**验证**：`pytest tests/test_providers* tests/test_config.py` 全绿。

---

## T3 reminder 注入调度 + Plan Mode 迁移

**文件**：`src/mewcode/sysprompt/reminders.py`、`src/mewcode/agent/loop.py`、`src/mewcode/tui/app.py`、`tests/test_agent_loop.py`（追加）

- `PlanModeReminder`：`REMINDER_FULL_EVERY = 5`；第 1/每满 5 轮完整、其余精简
- `AgentLoop.__init__(..., reminder=None)`；run 内每轮 stream 前：
  `reminder_for(round_idx)` 非空 → 复制末条 user 消息、尾部追加 `ReminderBlock`、**不改 conv 原件**
- app：`/plan` 创建 `PlanModeReminder()` 传入下一次 `loop.run`；`/do` 置 None；删除 `_PLAN_SUFFIX` 拼 system 的旧路径

**测试要点**（FakeProvider.requests 断言注入效果）：

- 第二轮请求 messages 末条 user 末尾含 `<system-reminder>` 文本
- conv.messages 长度与内容与未注入时一致（原件无污染）
- PlanModeReminder 轮次节奏：full@1, brief@2–4, full@5
- reminder=None → messages 原样

**验证**：`pytest tests/test_agent_loop.py` 全绿。

---

## T4 工具 description 强化 + usage 行

**文件**：`src/mewcode/tools/{file_tools,command,search}.py`、`src/mewcode/tui/app.py`

- 六个工具 description 按 plan §2.9 表追加规则句
- UsageOut 消费：每轮结束 dim 行 `· in X · out Y · cache_read Z`（无字段省略）

**测试要点**：

- `_fmt` 千位缩写（1200→"1.2k"、340→"340"）
- description 断言含关键词（防止后续编辑丢规则）

**验证**：`pytest` 全绿。

---

## T5 端到端验收

- `cache_prompt: true` 跑两轮问答 → 第二轮 usage 行应见 `cache_read`
- `cache_prompt: false` 对照 → 无 cache_read
- spec §5 五个场景逐项过
- 按 [checklist.md](checklist.md) 勾选

---

## 进度追踪

| 任务 | 状态 |
|------|------|
| T1 模块+composer | ☑ |
| T2 providers 结构化+cache | ☑ |
| T3 reminder+PlanMode 迁移 | ☑ |
| T4 description+usage 行 | ☑ |
| T5 端到端验收 | ☑ |
