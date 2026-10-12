# MewCode · Phase 10 任务清单（Task）

> 按 [plan.md](plan.md) 拆解。每任务：写测试 → 实现 → 跑验证 → 提交。

## T1 模型与加载器

**文件**：`skills/model.py`、`skills/loader.py`、`tests/test_skill_loader.py`

- `SkillStub` / `Skill` / `SkillParseError`
- `parse_frontmatter`：`---` 围栏 + yaml.safe_load；name/desc 必填；mode ∈ {shared,fork}
- `scan_layers`：三级目录（project > user > builtin）→ index + errors；坏文件跳过记 errors；白名单核对 registry + 目录型 `tools/*.json` 推出的工具名；专属工具撞内置名 → errors
- `load_body`：读正文；目录型生成 `ScriptTool`
- `render(body, args)`：`{{args}}` 替换

**测试要点**：

```python
# frontmatter 缺 --- → SkillParseError；yaml 坏 → SkillParseError
# 缺 name/desc → errors + 不进 index
# project 覆盖 user 同名；bad.md 坏 → 其余正常进 index + errors 一条
# tools: [no_such_tool] → errors + skill 禁用
# 目录型 tools/x.json → 专属工具名进 stage1 可校验集合
# render("做 {{args}}", "提交") == "做 提交"；无参 → "做 "
```

**验证**：`pytest tests/test_skill_loader.py` 全绿。

---

## T2 管理器 + 白名单

**文件**：`skills/manager.py`、`skills/tool.py`、`tools/base.py`、`tools/registry.py`、`sysprompt/reminders.py`、`tests/test_skill_manager.py`

- `SkillManager(registry, config, provider_factory, index, errors)`：
  `activate(name,args)`（mtime 热更新）/ `rendered_sops()` / `allowed()` / `clear_active()` / `run_fork(skill,args,conv)`
- `SkillTool`：`is_system_tool=True`；shared → 返回激活确认 + SOP；fork → `run_fork` 返回摘要
- `ToolContext`：`allowed_tools: frozenset | None = None`
- `registry.execute`：白名单外调用 → `ToolResult("工具不在当前白名单", is_error=True)`
- `specs_filtered(specs, allowed)` 辅助
- `ChainReminder` / `SkillReminder`

**测试要点**：

```python
# activate → active 含名、rendered_sops 出 SOP、{{args}} 已替换
# 双 skill 白名单并集；专属工具名计入 allowed；无 tools 字段不收窄 → None
# execute 白名单外 → is_error；skill 工具不受拦
# clear_active → active 空 + 专属工具从 registry 摘除 + allowed → None
# SkillReminder 无 active → None；有 → 每轮全量 SOP
# ChainReminder 拼接 plan + skill
# run_fork：FakeProvider 脚本 → 返回终复文本；fork ctx 无 skill 工具
# history 截取边界对齐：首条为 assistant/tool_result 型 → 向前扩展至普通 user 文本
# model 覆盖 → provider_factory 收到 replace 后的 config
# 激活不存在 → 错误文本含可用列表
```

**验证**：`pytest tests/test_skill_manager.py` 全绿。

---

## T3 接线 + 内置样板

**文件**：`app.py`、`commands/builtins.py`（/skills + /clear 联动）、`commands/base.py`（env + skill_manager 字段）、`skills/builtin/*.md`、`tests/test_skill_wiring.py`

- `run_repl`：scan（errors→warn 行）→ manager → ctx.allowed_tools → extra 模块 `skills:index` → 斜杠命令注册
- `ask()`：`ctx.allowed_tools = manager.allowed()`、specs 过滤、`ChainReminder([plan, skill_reminder])`
- `/skills`：索引列表（name/desc/mode/层）+ `*` 激活标记
- `/clear`：`manager.clear_active()`
- `builtin/commit.md`、`review.md`、`test.md`

**测试要点**：

```python
# /skills → 含三个内置 + 激活标记
# /commit args → activate + send_prompt 收到 args
# /clear → active 空
# ask 内 ctx.allowed_tools 已按 active 收窄（间接验证）
```

**验证**：`pytest` 全量绿 + 手动 smoke。

---

## T4 端到端验收

- checklist 逐项过；重点：`/commit` 真实跑通、`/test` fork 摘要回流、热更新、白名单效果、`skill` 工具自主激活

---

## 进度追踪

| 任务 | 状态 |
|------|------|
| T1 模型与加载器 | ✅ `e2ef808` |
| T2 管理器 + 白名单 | ✅ `782028f` |
| T3 接线 + 样板 | ✅ 本次提交 |
| T4 端到端验收 | ☐ 待手动验收 |
