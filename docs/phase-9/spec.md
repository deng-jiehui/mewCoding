# MewCode · Phase 9 规格说明（Spec）——斜杠命令注册分发

> 目标：命令注册中心 + 分发器，斜杠输入绕过 Agent 直接执行本地操作或触发预设提示词。
> 常用操作响应快、省 Token、行为确定。

## 范围

**做**：注册中心（元数据 + 别名冲突启动期检测）、解析器、三类命令、UI 适配层、Tab 补全、10+1 内置命令。

**不做**：用户自定义命令、动态生成提示词、命令级权限控制（留给 Skill）；命令管道/组合执行。

## 功能需求

### FR-1 命令模型（`commands/base.py`）

```python
@dataclass(frozen=True)
class Command:
    name: str                       # 主名，小写
    handler: Callable[[CommandHost, str], Awaitable[None]]
    kind: Literal["local", "ui", "prompt"]
    desc: str
    usage: str = ""                 # 用法示例
    aliases: tuple[str, ...] = ()
    arg_hint: str = ""              # 参数提示
    hidden: bool = False            # 不进补全与 /help
```

- `kind` 语义：`local` 纯本地操作；`ui` 影响界面状态（模式/状态栏）；`prompt` 产出预设提示词送对话
- `kind` 是**分类标注**，分发行为统一走 handler；Skill 阶段可挂权限

### FR-2 注册中心（`commands/registry.py`）

- `CommandRegistry(commands)`：构造时把 `name + aliases` 拍平建表——**撞名立即抛 `CommandConflictError`**（cli 捕获 → stderr + exit 2，启动期炸）
- `lookup(name) -> Command | None`：大小写不敏感（lower 后查表）
- `complete(prefix) -> list[str]`：非隐藏命令的 name+aliases 前缀匹配，返回完整命令串（含 `/`）
- `help_lines() -> list[str]`：非隐藏命令的 `name usage —— desc` 行，按 name 排序
- `parse(text) -> tuple[name, args] | None`：`^/` 进入解析；第一个空格前为命令名（lower）、后为 args（strip）；空输入/`/` 单字符 → None

### FR-3 UI 适配层（`commands/base.py` Protocol）

命令 handler 只依赖此接口，不碰 prompt_toolkit/rich：

```python
class CommandHost(Protocol):
    def show(self, text: str, level: str = "info") -> None     # 显示消息
    async def send_prompt(self, text: str) -> None             # 送入对话走 ask()
    def set_plan(self, on: bool) -> None                       # 切模式
    def status_info(self) -> dict                              # 模型/会话/token 估算等
    def refresh_toolbar(self) -> None                          # 刷状态栏
    def quit(self) -> None                                     # 请求退出
```

### FR-4 业务依赖（`CommandEnv`）

注册时注入的依赖包：`conv / compactor / session_store / note_store / permission / provider / config`。

`send_prompt` 的实现把文本当用户输入走 `ask()` 通道——prompt 类命令与正常提问完全同路径（权限、压缩、存档全生效）。

### FR-5 分发器

- `run_repl` 输入循环：`if await dispatch(text, host, env, registry): continue`
- 未命中命令 → `未知命令 /xxx，输入 /help 查看可用命令`（warn 级）
- handler 异常 → catch 显示错误行，不炸 REPL

### FR-6 Tab 补全

- `CommandCompleter(Completer)`：仅当 `text.startswith("/")` 且**不含空格**时补（参数不补）
- 单匹配直接补全；多匹配走 prompt_toolkit 原生候选菜单；隐藏命令不进候选

### FR-7 内置命令

| 命令 | 别名 | kind | 行为 |
|---|---|---|---|
| /help | — | local | 列出非隐藏命令 |
| /compact | — | local | `compactor.before_request(manual=True)`，输出事件行 |
| /clear | — | ui | 换新 session id + `conv.clear()` + 重建 compactor |
| /plan | — | ui | 进计划模式 + 状态栏 `[PLAN]` |
| /do | — | ui | 退计划模式 + `[DEFAULT]` |
| /session | resume | local | 无参列表；N/前缀恢复（截断/提醒/先压/换 id） |
| /memory | — | local | 显示双域记忆索引 |
| /permission | mode | ui | 无参显示当前；`strict|default|permissive` 切换 + 刷状态栏 |
| /status | — | local | 模型、协议、会话 id、消息数、token 估算、账本规模 |
| /review [目标] | — | prompt | 预设审查提示词 → `send_prompt`；无参 = 审查未提交改动 |
| /exit | quit | local | `host.quit()` |

- `/review` 预设词：`请审查{args or "当前工作区未提交的改动（用 git diff/status 查看）"}，关注正确性、边界情况、可读性，按严重程度列出问题。`

### FR-8 状态栏联动

- toolbar 模式标记常驻：`[PLAN]`（plan 中）/ `[DEFAULT]`（常规）；`/permission` 切换后追加当前权限模式
- `set_plan`/`permission 切换` 后调 `refresh_toolbar()`

## 不变量

- I-1 启动期全量校验：别名冲突不可能漏到运行时
- I-2 命令只经 `CommandHost` 触 UI：命令实现可脱离 prompt_toolkit 单测
- I-3 prompt 类命令与正常输入完全同路径（权限/压缩/存档不衰减）
- I-4 未命中命令绝不进 `conv`（不产生脏历史）
- I-5 隐藏命令不进补全与 /help，但可被直接输入执行

## 错误与降级

| 场景 | 行为 |
|---|---|
| 注册撞名 | 启动即 CommandConflictError → exit 2 |
| handler 抛异常 | 显示 `命令执行失败：...`，REPL 继续 |
| `/session` 存档禁用 | 提示并返回 |
| prompt 命令无参 | 用预设默认目标 |
