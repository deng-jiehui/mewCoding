# MewCode · Phase 10 实施计划（Plan）

> 依 [spec.md](spec.md)。新增 `src/mewcode/skills/`；改动面：`tools/base.py`（ctx 字段）、
> `tools/registry.py`（白名单硬拦）、`sysprompt/reminders.py`（ChainReminder）、`app.py`（接线）、builtins（/skills、/clear 联动）。

## 架构

```
skills/
├── model.py     # SkillStub(stage1 索引项) / Skill(meta+正文+专属工具) / parse_frontmatter
├── loader.py    # scan_layers() → (index, errors)；load_body(stub) → Skill
├── manager.py   # SkillManager：activate/rendered_sops/allowed/run_fork/clear_active/rescan
├── tool.py      # SkillTool(is_system_tool=True)——模型激活入口
└── builtin/     # commit.md / review.md / test.md
```

```
启动：scan_layers → index 进 system 模块 + 白名单校验 errors 警告
      → 逐 skill 注册 /{name} 斜杠命令
每轮：ask() → ctx.allowed_tools = manager.allowed()
      → specs 按白名单过滤
      → reminder = ChainReminder([plan, SkillReminder(manager)])
激活：skill 工具 / /{name} 命令 → activate(name, args)
      → mtime 变了重解析（热更新）→ 正文渲染 {{args}}
      → 目录型注册专属工具 → active.add
      → shared：SOP 进 reminder；fork：run_fork 摘要回流
```

## 实施步骤

### T1 模型与加载器（model + loader）

- `SkillStub`：name/desc/tools/mode/history/model/source_path/layer/dir_tools/mtime
- `parse_frontmatter(text) -> (dict, body)`：`---` 围栏拆分 + yaml.safe_load；坏格式抛 `SkillParseError`
- `scan_layers(registry, layers) -> (index, errors)`：frontmatter 校验（name/desc 必填、mode 枚举、专属工具名白名单核对）、同名高层覆盖
- `load_body(stub) -> Skill`：读正文 + 目录型解析 `tools/*.json` 生成 `ScriptTool`（subprocess 执行 `.py`）
- 测试：三级覆盖、坏文件跳过、白名单校验、目录型工具名推出、`{{args}}` 渲染

### T2 管理器 + 白名单（manager + tool + ctx/registry 改动）

- `SkillManager`：index/active/`activate`/`rendered_sops`/`allowed`/`clear_active`/`run_fork`
- `ScriptTool(Tool)`：`sandbox_path_param=None`，subprocess `sys.executable xxx.py`，stdin JSON→stdout
- `SkillTool`：`is_system_tool=True`，`run` → `manager.activate` + shared/fork 分派
- `ToolContext.allowed_tools` 字段 + `registry.execute` 硬拦 + `specs` 过滤辅助 `specs_filtered(allowed)`
- `ChainReminder` + `SkillReminder`
- 测试：activate 渲染、白名单并集、execute 硬拦、clear 复位、fork 用 FakeProvider 验证摘要回流、禁嵌套

### T3 接线（app.py + builtins + 内置样板）

- `run_repl`：scan → errors warn 行 → manager 建 ctx 字段 → index 模块进 `extra` → 斜杠命令注册 → `/clear` 加 `manager.clear_active()`
- `/skills` 命令（local）：列表 + 激活标记
- `ask()`：allowed_tools 赋值、specs 过滤、`ChainReminder`
- `builtin/*.md` 三个样板
- 测试：/skills 输出、skill 命令注册进 registry、/clear 复位 active

### T4 测试 + 验收

- 全量回归；手动 smoke：`/commit`、`/test` fork 摘要、`skill` 工具自主激活、热更新改文件重激活、白名单收窄效果

## 风险与对策

| 风险 | 对策 |
|---|---|
| fork 在工具执行内跑嵌套 loop 死循环烧 token | fork 禁 skill 工具 + max_iterations 复用配置 + 外层超时 60s 默认 |
| 白名单只过滤 specs 不够（幻觉调用绕过） | `ctx.allowed_tools` 在 `registry.execute` 硬拦双保险 |
| SOP 每轮全量重发吃 token | 接受的代价——指令完整性优先；skill SOP 本就短 |
| 目录型脚本安全 | subprocess 跑用户文件——与 run_command 同级风险，权限管线照常拦 `ScriptTool` |
| /clear 漏清专属工具 | `clear_active` 一并从 ToolRegistry 摘除 |
