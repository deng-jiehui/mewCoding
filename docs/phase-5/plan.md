# MewCode · Phase 5 实现方案（Plan）—— 五层防御权限系统

> 对应 [spec.md](spec.md)。本文件给出模块划分、接口签名与求值细节；步骤见 [task.md](task.md)。

## 1. 架构

```
新增 src/mewcode/permission/
├── __init__.py     # re-export
├── blacklist.py    # DANGEROUS_PATTERNS + check_command()
├── sandbox.py      # check_path() 符号链接解析 + 前缀判定
├── rules.py        # Rule 解析/匹配 + RuleSet 三层 YAML 加载 + 会话层
├── modes.py        # PermissionMode 枚举
└── engine.py       # PermissionEngine.decide() → Verdict

改动：
tools/base.py       # 删 requires_confirmation；ToolContext +permission +permission_ask
tools/registry.py   # execute 插入权限管线
tools/command.py    # 删 requires_confirmation 属性
config.py           # +permission_mode
tui/app.py          # /mode 命令 + ask 弹窗 + toolbar 模式角标 + confirm 回调移除
cli.py              # engine 装配（三层规则文件加载）
.gitignore          # +.mewcode/rules.local.yaml
```

## 2. 接口设计

### 2.1 判定结果（permission/modes.py 或 engine.py）

```python
PermissionMode = Literal["strict", "default", "permissive"]

@dataclass(frozen=True)
class Verdict:
    action: Literal["allow", "deny", "ask"]
    reason: str = ""          # deny/ask 时给出原因（回灌给模型/显示给用户）
```

### 2.2 黑名单（permission/blacklist.py）

```python
DANGEROUS_PATTERNS: list[tuple[re.Pattern, str]]  # (编译后正则, 人话原因)

def check_command(command: str) -> str | None:
    """命中返回原因串，未命中返回 None。"""
```

正则按"清洗后命令"匹配：`command.strip()`，`re.IGNORECASE`。清单按 spec FR-1 表落实，含 POSIX 与 Windows 双平台样例。

### 2.3 沙箱（permission/sandbox.py）

```python
def check_path(path: str | None, cwd: Path) -> str | None:
    """逃逸返回原因串，安全或 path 为 None 返回 None。"""
    if not path:
        return None
    root = cwd.resolve()
    target = (cwd / path).resolve()          # resolve(strict=False) 不炸不存在路径
    if target.is_relative_to(root):
        return None
    return f"路径 {path} 解析后越过项目目录（{root}）"
```

哪些工具走沙箱、用哪个参数——工具侧元数据声明：

```python
# tools/base.py Tool 基类新增
sandbox_path_param: str | None = "path"   # 默认查 path；run_command 置 None
```

### 2.4 规则（permission/rules.py）

```python
@dataclass(frozen=True)
class Rule:
    verdict: Literal["allow", "deny"]
    tool: str
    pattern: str            # 模式串（原样保留）
    source: str             # 来源层："session"|"local"|"project"|"user"

    @classmethod
    def parse(cls, verdict, expr, source) -> Rule: ...
        # expr = "run_command(git *)" → tool="run_command", pattern="git *"
        # 语法错抛 RuleSyntaxError

    def matches(self, tool_name: str, arg_value: str | None) -> bool:
        # tool 名不等 → False
        # pattern == "*" → True（整工具维度）
        # run_command → fnmatch.fnmatchcase(arg_value, pattern)
        # 其他 → PurePath(arg_value).match(pattern) or fnmatch fallback
```

匹配目标值由调用方从 arguments 中取（command / path），规则不感知参数名。

```python
class RuleSet:
    """分层规则：tiers 从高优先级到低。"""

    def __init__(self): self._tiers: list[list[Rule]] = [[], [], [], []]

    def add_session(self, rule: Rule): self._tiers[0].append(rule)
    def load_file(self, path: Path, source: str): ...   # 解析 YAML append 到对应 tier

    def decide(self, tool_name: str, arg_value: str | None) -> Verdict | None:
        """逐层逐条查，首个命中返回 Verdict；全落空返回 None（交给模式兜底）。"""
```

YAML 形态（`rules:` 顶层键下的列表，每条单键 allow/deny）：

```yaml
rules:
  - deny: "run_command(rm -rf *)"
  - allow: "read_file(**)"
```

解析宽容度：文件不存在→跳过；YAML 错/规则语法错→收集警告返回 `list[str]`，不 raise。

### 2.5 引擎（permission/engine.py）

```python
class PermissionEngine:
    def __init__(self, cwd: Path, mode: PermissionMode = "default"):
        self.rules = RuleSet()
        self.mode = mode

    async def decide(self, tool, arguments, ask) -> Verdict:
        """五层管线。tool: Tool 实例；ask: HITL 回调（仅需要时调用）。"""
        # 1. 黑名单（run_command + command 参数）
        # 2. 沙箱（tool.sandbox_path_param 取参数值）
        # 3. rules.decide(tool.name, arg_value) → 命中即返回
        # 4. 模式兜底：strict→deny / permissive→allow / default→ask
        # 5. ask → ask(tool.name, display) 得 "y"|"a"|"p"|"n"
        #    a → add_session(Rule allow tool(字面值))
        #    p → 同上 + 写 .mewcode/rules.local.yaml
        #    n → deny
```

`arg_value` 提取：`arguments.get("command") or arguments.get("path")`——按工具语义，run_command 用 command、文件类用 path、其他 None。

### 2.6 execute 接入（tools/registry.py）

链序更新：

```python
unknown → params_model 校验 → allow_read_only 硬拦（plan）→
  ctx.permission.decide(tool, args, ctx.permission_ask)：
      deny  → ToolResult(f"权限拒绝: {reason}", is_error=True) 直接返回
      allow/ask-approved → 继续
→ tool.run()
```

`ctx.confirm`/`requires_confirmation` 删除；`permission_ask` 签名：

```python
AskFn = Callable[[str, str], Awaitable[str]]  # (工具名, 展示串) -> "y"|"a"|"p"|"n"
```

ToolContext 新字段：`permission: PermissionEngine | None`（None = 全放行，测试/极简场景）、`permission_ask: AskFn | None`。

### 2.7 TUI（app.py）

- `/mode` 命令：`/mode` 显示当前；`/mode strict|default|permissive` 切换 `engine.mode`
- toolbar：`{protocol} · {model} · {mode}`（default 不显示，strict/permissive 显示）
- `permission_ask` 实现：`session.prompt_async` 拿用户选择；返回 "y"/"a"/"p"/"n"
- 提示文本含工具名+参数摘要；`confirm_paused` 机制沿用（弹窗期间暂停 Esc watcher）

### 2.8 永久规则写盘

`p` 选项 → 向 `.mewcode/rules.local.yaml` 追加：

```python
# 读旧内容（不存在→{"rules": []}），append {"allow": "tool(值)"}，yaml.safe_dump 回写
```

用 `yaml`（项目已依赖 PyYAML）。文件注释头在首次创建时写入。

## 3. 测试策略

| 层 | 用例 |
|----|------|
| blacklist | 每条清单正则命中样例；正常命令放行；大小写；`rm -rf ./x`（相对路径，允许）与 `rm -rf /`（拦）区分 |
| sandbox | tmp_path 下建符号链接指向外部 → deny；`..` 逃逸 → deny；正常子路径 → 放行；path=None 放行 |
| rules | parse 合法/非法语法；fnmatch 命中；PurePath `**` 匹配；四层优先级（同名规则高层盖低层）；首命中即返回 |
| engine | strict 未命中→deny；default→ask 回调被调；permissive→allow；黑名单无视 permissive；`a`/`p` 选项写规则后二次调用直接 allow |
| execute | deny → ToolResult is_error + 回灌文本含"权限拒绝"；不走 run() |
| app | /mode 切换；ask 弹窗四选项映射 |
| 持久化 | `p` 后 rules.local.yaml 内容可读回并被新 RuleSet 加载 |

不碰网络：HITL 回调注入假实现。

## 4. 风险与边界

- **Windows 沙箱**：`resolve()` 处理 junction/8.3 短名前缀差异；测试覆盖 symlink 逃逸
- **fnmatch 的 `*` 不跨 `/`**：路径模式统一用 `PurePath.match`（语义正确处理 `**`）；command 用 fnmatch
- **规则里的参数值**：`run_command(git *)` 匹配整串 command；"本会话/永久"记的是参数字面值精确规则（pattern 需转义 glob 元字符：`fnmatch.translate` 逆不过来，直接存字面串+匹配时相等比较或 escape 后 fnmatch——实现用 `re.escape` + 两端包精确匹配，即"精确规则"pattern 就是字面串，matches 走 `==` 当 pattern 无 glob 元字符，走 fnmatch 当有）
- **简化**：pattern 匹配统一 `fnmatch.fnmatchcase`（命令与路径皆然），路径先做 `posixpath` 化（`\\`→`/`）保证 `**` 跨平台一致；规则字面串含 `*?[]` 时即 glob——精确串同样走 fnmatch（无元字符时 fnmatch==相等），无需区分"精确规则"概念
