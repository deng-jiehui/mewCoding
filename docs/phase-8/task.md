# MewCode · Phase 8 任务清单（Task）

> 按 [plan.md](plan.md) 拆解。每任务：写测试 → 实现 → 跑验证 → 提交。

## T1 指令文件（instructions）

**文件**：`memory/instructions.py`、`memory/__init__.py`、`tests/test_instructions.py`

- `load_instructions(cwd, home)` → `list[SystemBlock]`：三层各一块（缺失跳过），`cache=False`
- `_expand`：`@relpath` 行内联展开；深度 ≤5；visited 绝对路径防环；resolve 必在本层根域内
- 跳过情形行尾附注：`[include 跳过：循环|越界|不存在|超深]`

**测试要点**：

```python
# 三层顺序：项目根 > .mewcode > 用户级；缺失层跳过
# @a.md 行展开为目标内容；嵌套 include 递归
# 深度 >5 → 附注超深
# a→b→a 循环 → 第二次原地附注
# @../outside.md → 越界附注；@missing.md → 不存在附注
# 文件读失败（权限）→ 该层跳过不炸
```

**验证**：`pytest tests/test_instructions.py` 全绿。

---

## T2 会话存档（session）

**文件**：`memory/session.py`、`conversation.py`（listener 钩子）、`tests/test_session.py`

- `SessionStore`：`new_session`（`YYYYMMDD-HHMMSS-xxxx`）、`bind`、`message_added`、`history_rebuilt`、`list_sessions`、`load`、`gc`
- 行协议：m 行逐消息；compact 标记行 + 全量重发 m 行；每行 `flush()+fsync`
- `Conversation(listener=None)` 构造注入：`add*`/`add_tool_results` → `message_added`；`replace_range`/`clear` → `history_rebuilt`
- `load`：坏行跳过计数；最后 compact 标记之后的 m 行；悬空 tool_use 截断；返回 `(messages, warnings)`
- `gc(30)`：mtime 超龄删除

**测试要点**：

```python
# 写三消息 → 文件 3 行 → load 还原等值（含 ToolUse/ToolResult/Reminder 往返）
# 中间插坏行 → 跳过，warnings 记数
# history_rebuilt 后 load → 只读 compact 标记后的内容（旧 m 行不回魂）
# 尾部 assistant 带 tool_use 无结果 → 截断到该消息之前
# list_sessions：mtime 倒序、标题=首条 user 截 60 字、msg 计数正确
# gc：伪造 31 天 mtime → 删除；7 天保留
# id 生成格式 + 两次生成不撞
```

**验证**：`pytest tests/test_session.py` 全绿。

---

## T3 自动笔记（notes）

**文件**：`memory/notes.py`、`tests/test_notes.py`

- `NoteStore`：双域路径、`_slugify`、`index_text`、`rebuild_index`、`_parse_ops`、`_apply`、`update`、`should_update`
- frontmatter：`yaml.safe_dump` 生成 + `---` 块切分解析
- `should_update`：5 回合计数 OR 用户消息含记忆关键词
- `update`：`stream(tools=[])` → JSON ops → 应用 → 双域 `rebuild_index`

**测试要点**：

```python
# should_update：连续 4 次普通输入 False，第 5 次 True；含"记住"立即 True
# write op → 文件存在、frontmatter 三字段、正文落盘
# 同名 write → 覆盖更新
# delete op → 文件消失
# index_text → 每笔记一行 - [name](file) — desc；按文件名排序
# >200 行 → 截断 + 头部警告行；>25KB 同
# LLM 返回非 JSON / ops 缺字段 → 静默 0 条
# scope=user → ~ 域；scope=project → cwd 域；非法值丢弃
# FakeProvider 全链路：完成 → update → 文件 + 索引都在
# slug 重名 → -2 后缀
```

**验证**：`pytest tests/test_notes.py` 全绿。

---

## T4 接线（app + config + gitignore）

**文件**：`app.py`、`config.py`、`cli.py`、`config.example.yaml`、`.gitignore`、`tests/test_memory_wiring.py`

- config：`memory_enabled=True`、`session_persist=True` + 非 bool 报错
- 启动：instructions → extra_modules 常驻；SessionStore bind + `gc()`
- `ask()`：`build_system(config, extra_modules=[*instr_blocks, *note_index_blocks])`
- `AgentDone("completed")` → `should_update` 判定 → fire-and-forget `notes.update`（全吞异常）
- `/resume`（列表/加载/悬空截断/超时提醒/超限先压） + `/memory` 显示 + `/clear` 换新 session
- `.gitignore`：`.mewcode/sessions/`、`.mewcode/memory/`

**测试要点**：

```python
# index_text 每次 ask 重读：先写笔记 → 下轮 extra_modules 含索引行
# update 后台任务：AgentDone 后 asyncio.sleep(0) → 笔记落盘
# 异常路径：provider 挂 → create_task 不炸主循环
```

**验证**：`pytest` 全量绿 + 手动 smoke。

---

## T5 端到端验收

- checklist 逐项过；重点：两层指令文件生效、/resume 恢复、四类笔记落盘、索引注入
- 更新 task/checklist，最终提交

---

## 进度追踪

| 任务 | 状态 |
|------|------|
| T1 指令文件 | ✅ `42dc008` |
| T2 会话存档 | ✅ `b550d49` |
| T3 自动笔记 | ✅ `1e7f88d` |
| T4 接线 | ✅ 待提交 |
| T5 端到端验收 | ☐ 待手动 |
