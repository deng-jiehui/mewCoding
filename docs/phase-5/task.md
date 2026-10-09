# MewCode · Phase 5 任务清单（Task）

> 按 [plan.md](plan.md) 拆解。每任务：写测试 → 实现 → 跑验证 → 提交。

## T1 黑名单 + 沙箱

**文件**：`src/mewcode/permission/{__init__,blacklist,sandbox,modes}.py`、`tests/test_permission.py`

- `DANGEROUS_PATTERNS` 编译正则 + `check_command(cmd) -> reason|None`
- `check_path(path, cwd) -> reason|None`：`resolve()` 后 `is_relative_to`；tmp_path + 真符号链接测逃逸
- `PermissionMode` Literal 类型

**测试要点**：

```python
# 黑名单样例命中：rm -rf /、curl x | sh、shutdown、format c:、Remove-Item -Recurse C:\
# 放行：rm -rf ./build、ls、git status、echo hi
# 沙箱：tmp/inside/a.txt 放行；tmp/link→outside deny；"../.." deny；None 放行
```

**验证**：`pytest tests/test_permission.py` 全绿。

---

## T2 规则引擎

**文件**：`src/mewcode/permission/rules.py`、`tests/test_rules.py`

- `Rule.parse(verdict, "tool(pattern)", source)`：语法校验（括号配对、工具名非空）
- `matches(tool_name, arg_value)`：tool 不等→False；pattern=="*"→True；fnmatch（路径先 `\\`→`/`）
- `RuleSet`：四层 tiers；`load_file(path, source)` 读 YAML、宽容失败收 warnings；`decide` 首命中返回
- 会话层 `add_session`

**测试要点**：

```python
# 解析："run_command(git *)" ok；"bad"（无括号）报错
# 匹配：run_command("git status") 命中 "run_command(git *)"；
#        edit_file("src\\a\\b.py") 命中 "edit_file(src/**)"（反斜杠归一）
# 优先级：会话层 deny 盖过项目层 allow
# 宽容：坏 YAML 文件返回 warnings 不 raise
```

**验证**：`pytest tests/test_rules.py` 全绿。

---

## T3 引擎 + 模式 + HITL 决策

**文件**：`src/mewcode/permission/engine.py`、`tests/test_engine.py`

- `PermissionEngine(cwd, mode, rules)`、`decide(tool, arguments, ask)` 五层管线
- `a`/`p` 落规则：`Rule("allow", f"{name}({value})", "session")`；`p` 额外 yaml 追加写 `.mewcode/rules.local.yaml`
- `arg_value` 提取：`command` 优先，其次 `path`，否则 None

**测试要点**（ask 用注入假回调）：

- strict+无规则 → deny，不回调 ask
- default+无规则 → ask 回调触发；返回 "n" → deny
- permissive+无规则 → allow；但黑名单命中仍 deny
- `a` 后第二次同调用 → 直接 allow 不再问
- `p` 后 `.mewcode/rules.local.yaml` 落盘且 RuleSet 重新加载可命中
- 沙箱逃逸 deny 且 ask 不被调

**验证**：`pytest tests/test_engine.py` 全绿。

---

## T4 execute 接入 + TUI 接线

**文件**：`tools/{base,registry,command}.py`、`config.py`、`tui/app.py`、`cli.py`、`.gitignore`、`tests/`（回归+新增）

- `Tool`：`requires_confirmation` 删除、`confirm_text` 删除；新增 `sandbox_path_param = "path"`，run_command 置 `None`
- `ToolContext`：`confirm` → 删；`+permission: PermissionEngine|None`、`+permission_ask`
- `registry.execute`：校验后插 `permission.decide`；deny→错误 ToolResult 返回
- `config.permission_mode` + `/mode` 切换 + toolbar 角标 + ask 弹窗
- `.gitignore`：`.mewcode/rules.local.yaml`
- cli：装配 engine（加载三层规则文件）

**测试要点**：

- execute 全链：deny 短路、allow 正常 run、`a` 规则记忆生效
- `_usage_line` 等回归不破

**验证**：`pytest` 全绿 + 手动 smoke。

---

## T5 端到端验收

- 手动场景按 checklist C-1~C-15 逐项过
- 重点：`rm -rf /` 类输入直接拒；`/mode strict` 下白名单之外全拒；`p` 后重启进程仍放行
- 更新 task/checklist，最终提交

---

## 进度追踪

| 任务 | 状态 |
|------|------|
| T1 黑名单+沙箱 | ☐ |
| T2 规则引擎 | ☐ |
| T3 引擎+HITL | ☐ |
| T4 execute+TUI | ☐ |
| T5 端到端验收 | ☐ |
