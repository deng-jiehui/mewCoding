# MewCode · Phase 11 实施计划（Plan）

> 依 [spec.md](spec.md)。新增 `src/mewcode/hooks/`；改动面：`tools/base.py`、`tools/registry.py`、`app.py`。

## 架构

```
hooks/
├── model.py     # Action/Hook dataclass + load_files()（三层 YAML + 集中校验 + 分层保留上次成功版）
├── cond.py      # 条件编译与求值（复用 rules._glob_re + fnmatch + re）
├── actions.py   # run_command/run_prompt/run_http/run_agent（agent 占位）
└── engine.py    # HookEngine：fire/event payload/once/async/mtime 热更/失败隔离
                # HookReminder(ReminderPolicy)：prompt 队列 → 下次请求
```

```
启动：load_files(三层) → ruleset + warnings → HookEngine(ruleset, log=emit_line)
      → ctx.hooks = engine；registry.execute 自动接 tool_pre/tool_post
      → consume() 挂 RoundStart/AgentDone；ask() 入口挂 user_message
      → run_repl 尾部挂 session_start，退出路径挂 session_end
每轮：ChainReminder([plan, skill, hook_reminder]) —— prompt 动作进此通道
fire：stat mtime 变了 → reload_ruleset() 原子换 → 匹配 → 条件求值 → 动作分发
tool_pre command 非零 → deny → ToolResult(is_error) 回流
```

## 实施步骤

### T1 规则模型 + 条件（model + cond）

- `Action`/`Hook` frozen dataclass；`EVENTS`/`ACTION_TYPES` 枚举
- `load_files(paths) -> (ruleset, warnings)`：分层加载、条目校验、每层保留上次成功（文件层缓存）
- 条件编译：`compile_if(if_dict) -> Cond`；原子解析 `tool()/arg()/arg:path()/arg:re()/text()/text:re()/!`；
  `all|any` 互斥校验
- `Cond.eval(payload) -> bool`：字段缺失原子 False
- 测试：加载校验矩阵（合法/坏 YAML/坏条目/all+any/async+tool_pre/缺字段）、原子匹配矩阵（fnmatch/glob/re/!/字段不匹配）、any/all/无条件

### T2 动作 + 引擎（actions + engine）

- `actions.py`：command（subprocess shell + timeout + 退出码/stdout/stderr）、prompt（入队）、http（httpx.AsyncClient + timeout）、agent（记日志占位）；占位符 `{{x}}` 替换
- `HookEngine`：`fire(event, payload)`、`tool_pre(name,args)->deny|None` 便捷口、`aclose()`（async 残余任务 await+总超时）、once fired 集、mtime 懒重载（原子换集）、per-rule try/except → log
- `HookReminder`：`reminder_for` 返回队列 join 并清空
- 测试：fire 匹配/once/async 登记、tool_pre 拦截/放行/超时算放行、prompt 队列消费即清、热更换文件重扫、异常不抛、保留上次成功版

### T3 接线（base/registry/app）

- `ToolContext.hooks` 字段；`registry.execute` 两处调用
- `app.py`：装配 + 四处事件挂点 + `HookReminder` 进 `ChainReminder` + `aclose` 于 session_end
- 测试：execute 集成（拦/放/无 hooks）、reminder 拼进 ChainReminder

### T4 测试 + 验收

- 全量回归；手动 smoke：`hooks.yaml` 写 tool_pre 拦截 `rm`、session_start prompt 注入、async 命令火忘、热更改文件立即生效

## 风险与对策

| 风险 | 对策 |
|---|---|
| tool_pre 在 execute 里的位置错（早于校验则 args 未验证） | 校验后、权限前——参数已是 dict，安全拦截不浪费确认弹窗 |
| prompt 动作时机错位（本轮已错过 msgs） | 经 HookReminder 队列——RoundStart 时入队能赶上本轮，其余事件下轮生效，语义一致 |
| 热更中文件改一半 | 分层保留上次成功版，无版本才记 warning 跳过 |
| async 任务泄漏 | session_end `aclose` 统一 await + 取消 |
| once 持久化需求 | 本期明确内存态，文档注明后续可挂 SessionStore |
