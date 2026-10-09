# MewCode · Phase 5 需求规格（Spec）—— 五层防御权限系统

## 1. 背景与目标

Phase 2–4 让 Agent 能自主执行工具，但权限控制只有一处：`run_command` 的固定确认弹窗。其余工具裸奔，也没有细粒度放行手段。

本阶段引入五层防御：黑名单硬拦 → 路径沙箱 → 规则引擎 → 权限模式 → 人在回路。**拒绝不终止 Agent Loop**，以错误结果回灌让模型调整策略。

## 2. 范围

**做**：

- 危险命令黑名单（正则硬拦，无配置入口）
- 路径沙箱（文件类工具限制在项目目录内，resolve 后前缀判定）
- 三层规则文件 + 会话级规则（`工具名(模式)` → allow/deny）
- 三档权限模式（strict / default / permissive），运行时 `/mode` 切换
- 人在回路：规则未命中时弹确认，支持本次 / 本会话 / 永久 三档
- `run_command` 旧 `requires_confirmation` 退役，确认职责由权限系统接管

**不做**：网络请求限制、资源配额（CPU/内存/磁盘）、审计日志、MCP 工具权限。

## 3. 权限管线

`registry.execute` 内链序：

```
未知工具 → 参数校验 → plan 只读拦(allow_read_only) → 权限管线 → confirm → run
                                                      │
        ┌──────────────────────────────────────────────┤
        ▼                                              ▼
 1. 黑名单硬拦（仅 run_command 的 command 参数）         deny → 回灌错误
 2. 路径沙箱（文件类工具的 path 参数）                   deny → 回灌错误
 3. 规则求值（会话 → 本地 → 项目 → 用户，首命中生效）      allow/deny
 4. 模式兜底：strict→deny / default→ask / permissive→allow
 5. ask → 用户选择 → once / session / permanent / deny
```

## 4. 功能需求

### FR-1 危险命令黑名单

- 对 `run_command` 的 `command` 参数做正则匹配，命中即 `deny`
- **无任何配置入口**，所有模式、所有规则都无法放开
- 初始清单（可增补）：

| 类别 | 命中样例 |
|------|----------|
| 整盘/递归删除 | `rm -rf /`、`rm -rf ~`、`rm -rf *`、`rd /s /q`、`del /s /q C:\`、`Remove-Item -Recurse -Force`（系统盘/家目录） |
| 磁盘操作 | `mkfs`、`dd of=/dev/`、`format`、`diskpart`、`> /dev/sd` |
| 关机重启 | `shutdown`、`reboot`、`poweroff`、`halt` |
| 管道执行 | `curl \| sh`、`curl \| bash`、`wget \| sh`、`wget \| bash` |
| 提权滥权 | `chmod -R 777 /`、`chown -R .* /` |
| fork 炸弹 | `:(){ :|:& };:` |

- 匹配按"清洗后的命令串"做：`command.strip()` 后正则 `re.search`（大小写不敏感）

### FR-2 路径沙箱

- 适用工具的 `path` 参数：`read_file`、`write_file`、`edit_file`、`find_files`、`search_code`
- 判定：`(cwd / path).resolve().is_relative_to(cwd.resolve())` 为 False → deny
- `resolve()` 展开符号链接、junction、`..`，防逃逸
- 无 `path` 参数或 path 为 None（search/find 默认根目录）→ 视为 cwd 自身，放行

### FR-3 规则引擎

- 规则语法：`工具名(模式)`，如 `run_command(git *)`、`edit_file(src/**)`
- 匹配对象：
  - `run_command` → `command` 整串，`fnmatch` 风格（`*` 任意、`?` 单字符）
  - 文件类工具 → `path` 值，`PurePath.match` 语义（`**` 跨层）
  - 无匹配参数的工具（无 path/command）→ 模式只能是 `*`（整工具维度）
- 规则文件 YAML 三层 + 内存会话层：

```yaml
rules:
  - deny: "run_command(rm -rf *)"
  - allow: "run_command(git *)"
  - allow: "read_file(**)"
```

| 层 | 位置 | 生效场景 |
|----|------|----------|
| 会话级 | 内存（HITL `a` 选项写入） | 本进程，重启失效 |
| 本地级 | `.mewcode/rules.local.yaml` | 个人对本项目的覆盖，应 gitignore |
| 项目级 | `.mewcode/rules.yaml` | 团队共享，可提交 |
| 用户级 | `~/.mewcode/rules.yaml` | 跨项目默认 |

- 求值顺序：会话 → 本地 → 项目 → 用户；每层内按声明顺序，**首个命中即返回其 allow/deny**，不再向下查

### FR-4 权限模式

- `config.permission_mode`：`strict | default | permissive`，默认 `default`
- `/mode <name>` 运行时切换（无参显示当前）；toolbar 显示当前模式角标
- 兜底语义（规则没命中时）：
  - `strict` → deny
  - `default` → ask（走人在回路）
  - `permissive` → allow
- 黑名单与沙箱不受模式影响，永远生效

### FR-5 人在回路

- `ask` 时 TUI 弹选择：

```
权限确认 ▸ run_command("npm install")
[y] 本次允许  [a] 本会话都允许  [p] 永久允许（写入 .mewcode/rules.local.yaml）  [n/N] 拒绝
```

- `y`：放行本次，不记规则
- `a`：向会话规则集追加 `allow tool(本次参数字面值)` 精确规则（精确匹配，非 glob）
- `p`：同上 + 追加写入 `.mewcode/rules.local.yaml`（目录不存在则创建）
- 其他/`n`/Ctrl+C/EOF：deny
- 选 `a`/`p` 时的规则参数：字符串参数取字面值；`run_command` 用整串 command

### FR-6 拒绝不终止循环

- 管线任何一层 deny → `ToolResult(f"权限拒绝: {原因}", is_error=True)` 回灌，模型可见原因并可调整策略（换命令、换路径、向用户解释）
- 与 `unknown_tool` 防线协同：权限拒绝**不算**未知工具，不累计 streak

### FR-7 requires_confirmation 退役

- `Tool.requires_confirmation` 字段删除；`confirm` 回调从 ToolContext 移除
- 权限系统接管所有"要不要问用户"的职责；`run_command` 在 default 模式下自然走到 ask
- `ctx.permission_ask: Callable(name, detail) -> Literal["y","a","p","n"]` 取代原 confirm

### FR-8 兼容与配置

- `config.permission_mode` 缺省 `default`；非法值报 ConfigError
- 规则文件解析失败（YAML 错、规则语法错）→ 启动警告但不崩，跳过该文件继续
- 无规则文件 → 空规则集，一切落到模式兜底

## 5. 非功能需求

- permission/ 层零 TUI/IO 依赖；ask 回调由 TUI 注入
- 规则匹配确定性：同输入同结果，无随机
- `resolve()` 对不存在的路径不抛异常（`strict=False`）
- 测试用 tmp_path 做真实符号链接逃逸验证

## 6. 关键决策记录

| 决策 | 结论 | 理由 |
|------|------|------|
| 会话规则不持久化 | `a` 只入内存 | 临时授权语义清晰；要持久选 `p` |
| 每层首命中即返回 | 不做跨层 merge | 可预测，用户级可被项目级精确覆盖 |
| run_command 不进沙箱 | 命令无法静态证明路径 | 黑名单+规则+HITL 三层兜底 |
| requires_confirmation 删除 | 权限系统统一接管 | 双确认烦人且职责重叠 |
| 永久规则写本地级 | rules.local.yaml | 不进团队共享文件，不污染项目规则 |
| 模式只影响"未命中"分支 | strict/default/permissive | 规则永远优先于模式（黑名单/沙箱更优先） |
