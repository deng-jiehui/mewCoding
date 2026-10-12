# MewCode · Phase 11 规格说明（Spec）——Hook 系统

> 目标：事件+条件+动作的规则引擎，生命周期关键点挂自动化动作。
> 格式化、拦截、上下文注入等重复工作从人工变机器；Hook 失败绝不中断主流程。

## 范围

**做**：三要素规则模型（event/if/action）、七条生命周期事件、条件 DSL（复用权限匹配器）、
command/prompt/http/agent 四种动作、tool_pre 拦截语义、once/async/timeout 执行控制、
三层 YAML 加载 + 集中校验、mtime 懒热更、失败隔离。

**不做**：agent 动作真实运行（占位，待 SubAgent 章节）、once 持久化、Hook 执行优先级排序。

## 功能需求

### FR-1 规则文件（三层合并）

- 层序：`./.mewcode/hooks.local.yaml` → `./.mewcode/hooks.yaml` → `~/.mewcode/hooks.yaml`（全部合并，无覆盖）
- 集中校验于加载期：坏条目跳过记 warning（启动/fire 时显示），其余正常生效

```yaml
hooks:
  - event: tool_pre               # 必填，七值之一
    if:                           # 可省略 = 无条件触发
      all:                        # all 与 any 互斥，同写 = 校验错
        - tool(run_command)
        - "!arg(*--safe*)"        # ! 前缀反向
    action:                       # 必填
      type: command               # command|prompt|http|agent
      run: "guard.sh {{arg}}"     # command 必填
      timeout: 10                 # 秒，command/http 可用，缺省 10
      async: false                # tool_pre 上为 true = 校验错
      once: false                 # 会话内只触发一次（内存态，不持久化）
      deny: "该命令被 hook 拦截"    # tool_pre 拦截时的拒绝原因模板
```

### FR-2 事件（七条，覆盖四层）

| event | 层 | 挂点 | payload |
|---|---|---|---|
| session_start | 系统 | run_repl 装配完成后 | cwd |
| session_end | 系统 | 正常退出前 | — |
| user_message | 消息 | ask() 入口 | text |
| assistant_message | 消息 | consume() 见 AgentDone(completed) | text |
| round_start | 轮次 | consume() 见 RoundStart（恢复迭代前） | round |
| tool_pre | 工具 | `registry.execute` 参数校验后、权限管线前 | tool/arg/args |
| tool_post | 工具 | run 返回后 | tool/arg/result/is_error |

`loop.py` 零改动：round 经事件流到达 `consume()`（RoundStart 在 msgs 计算前 yield，此时触发能赶上本轮）；tool 经 `ctx.hooks` 到达。

### FR-3 条件 DSL（`hooks/cond.py`，复用 `rules.py` 匹配器）

- 原子（字段与事件不匹配 → 该原子 False）：
  - `tool(<pat>)`：工具名 fnmatch
  - `arg(<pat>)`：工具 rule_arg 值 fnmatch；`arg:path(<glob>)` `_glob_re`；`arg:re(<rx>)` 正则
  - `text(<pat>)`：text payload fnmatch；`text:re(<rx>)` 正则
  - `!<atom>`：反向
- 逻辑：`if.all` 全真 / `if.any` 任一真；`if` 缺省 = 恒真
- 原子语法/正则在加载期预编译校验，坏原子 → 该条目记 warning 跳过

### FR-4 动作

| type | 字段 | 语义 |
|---|---|---|
| command | run, timeout, deny | shell 子进程（`cmd /c` / `sh -c`），timeout 强杀；tool_pre 上退出码非 0 = 拦截 |
| prompt | text | 入队 `HookReminder`，下次请求拼进末条 user 尾部（`<system-reminder>`），消费即清 |
| http | url, method, body, timeout | httpx 异步请求，2xx/非 2xx 均只记日志 |
| agent | prompt | **占位**：命中记日志「待 SubAgent 章节对接」，不执行 |

- 占位符：`{{tool}} {{arg}} {{text}} {{result}} {{round}}` 按事件 payload 替换（缺值→空串）
- tool_pre 拦截：command 非零退出 → `deny` 模板（缺省取 stderr 尾 200 字）作原因，
  `ToolResult("hook 拦截: {reason}", is_error=True)` 回流模型；`async:true` 配 tool_pre = 校验错

### FR-5 执行控制

- `once`：内存 fired 集（规则对象 id），会话内最多触发一次；规则集热更换后 fired 随旧集一并作废
- `async`：`create_task` 火忘，任务记入待办集；`session_end` 时 await 残余任务（总超时 5s）
- `timeout`：command/http 缺省 10s

### FR-6 热更（mtime 懒重载）

- `fire()` 入口 stat 三层文件 mtime，与缓存不一致 → 重扫 + 重校验 + **整体换规则集**（once fired 一并重置）
- 单层文件解析失败：**保留该层上次成功版本** + warning——改一半文件不至于让整个 hook 集闪断
- 文件被删：该层视为空（旧版本丢弃）

### FR-7 失败隔离与挂点

- `engine.fire(event, payload)` 每条规则独立 try/except → 失败只过 `log` 回调（warn 行），绝不向主流程抛
- `tool_pre` 的"拦截"是设计内返回值不是异常
- 挂点改动清单：
  - `tools/base.py`：`ctx.hooks` 字段
  - `tools/registry.py`：`execute` 加 tool_pre（校验后/权限前）+ tool_post（run 后）调用
  - `app.py`：装配 engine、session_start/end、user_message、round_start、assistant_message
  - `ToolContext.hooks` 同步进 fork 的 `sub_ctx`（`dataclasses.replace` 自动带）

## 不变量

- I-1 Hook 失败绝不影响 Agent 主流程（含拦截类：拦截是返回值不是异常）
- I-2 `loop.py`/`conversation.py` 零改动：全部挂点在 ctx/事件流/ask 边界
- I-3 tool_pre 拦截必为同步：异步拦截语义不成立，加载期堵死
- I-4 条件求值纯函数无副作用；动作副作用全部收敛在 actions.py
- I-5 热更换规则集是原子替换：不存在"半新半旧"的规则集生效

## 错误与降级

| 场景 | 行为 |
|---|---|
| YAML 文件语法坏 | 该层保留上次成功版 + warning |
| 条目校验失败（event 非法/字段缺/all+any 混用/async+tool_pre） | 跳过该条 + warning |
| 原子正则不可编译 | 条目跳过 + warning |
| command 超时 | 记日志，tool_pre 视为放行失败（非拦截） |
| http 失败/超时 | 只记日志 |
| agent 动作命中 | 记「未实现」日志 |
| async 任务未随 session_end 完成 | 总超时后取消丢弃 |
