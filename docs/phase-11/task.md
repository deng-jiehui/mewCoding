# MewCode · Phase 11 任务清单（Task）

> 按 [plan.md](plan.md) 拆解。每任务：写测试 → 实现 → 跑验证 → 提交。

## T1 规则模型 + 条件

**文件**：`hooks/model.py`、`hooks/cond.py`、`tests/test_hooks_model.py`

- `Action(type, run, url, method, body, text, timeout, async_, once, deny)`
- `Hook(event, cond, action)`
- `load_files(paths) -> (rules, warnings)`：三层合并、集中校验、分层保留上次成功版
- 校验：event ∈ 7 值、type ∈ 4 值、必填字段、all/any 互斥、async+tool_pre 非法、原子/正则可编译
- `compile_if` / `Cond.eval(payload)`

**测试要点**：

```python
# 合法 yaml → rules 数对、warnings 空
# yaml 语法坏 → 该层保留上次版 + warning；首次加载坏 → warning + 该层空
# event 非法 / type 非法 / command 缺 run / all+any 混用 / async+tool_pre → 各记 warning 跳过
# tool(run_command) 对 tool_pre payload True；字段不匹配（text() on tool_pre）→ False
# arg(*rm*) fnmatch / arg:path(**/*.py) glob / arg:re(^git) / !反向
# all 全真 True / any 任一 True / 无 if → True
```

**验证**：`pytest tests/test_hooks_model.py` 全绿。

---

## T2 动作 + 引擎

**文件**：`hooks/actions.py`、`hooks/engine.py`、`tests/test_hooks_engine.py`

- command：subprocess + timeout（Windows `cmd /c`，posix `sh -c`）；返回 (exit_code, stdout, stderr)
- prompt：engine 队列 `deque`；HookReminder.reminder_for 出 join 清空
- http：httpx.AsyncClient request，记状态码，异常转日志
- agent：`log("子 Agent 待对接")`
- `engine.fire`：mtime 检查 → 热更 → 匹配遍历 → eval → 动作分发；per-rule try/except
- `engine.tool_pre(name, args) -> str|None`：只收 command 动作的非零结果
- `engine.aclose`：async 任务集 await（总超时）+ httpx client 关闭
- once：fired 集挂规则 id，热更换集重置

**测试要点**：

```python
# fire tool_pre + command 退出0 → None 放行；非零 → deny 文本
# deny 字段模板渲染 {{arg}}
# once → 第二次 fire 不再执行（用计数脚本验证）
# async → fire 立即返回，任务已登记
# prompt → reminder_for 返回文本、二次调用 None
# 热更：改文件 mtime → 新规则生效；改坏 → 保留旧版 + warning
# hook 抛异常 → fire 正常返回 + log 收到
# aclose → 残余 async 任务被等待/取消
```

**验证**：`pytest tests/test_hooks_engine.py` 全绿。

---

## T3 接线

**文件**：`tools/base.py`、`tools/registry.py`、`app.py`、`tests/test_hooks_wiring.py`

- `ToolContext.hooks` 字段；`execute` 在参数校验后插 tool_pre、run 后插 tool_post
- `app.py`：三层路径装载 → engine → ctx.hooks；`consume()` RoundStart/AgentDone(completed) 挂点；
  `ask()` 入口 user_message；`ChainReminder` 加 HookReminder；session_start/end + `engine.aclose()`

**测试要点**：

```python
# execute：ctx.hooks 给 stub engine → tool_pre/tool_post 各被调一次，顺序正确
# 拦截：tool_pre deny → ToolResult is_error、run 未被调
# 无 hooks → 路径无变化（回归）
```

**验证**：`pytest` 全量绿 + 手动 smoke。

---

## T4 端到端验收

- checklist 逐项过；重点：tool_pre 拦截回流、session_start prompt 注入、async 火忘、热更生效

---

## 进度追踪

| 任务 | 状态 |
|------|------|
| T1 模型 + 条件 | ✅ `2045920` |
| T2 动作 + 引擎 | ✅ 本次提交 |
| T3 接线 | ✅ 本次提交 |
| T4 端到端验收 | ☐ 待手动验收 |
