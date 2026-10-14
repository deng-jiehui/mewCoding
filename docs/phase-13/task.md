# MewCode · Phase 13 任务清单（Task）

> 按 [plan.md](plan.md) 拆解。每任务：写测试 → 实现 → 跑验证 → 提交。

## T1 名校验 + git 封装 + Manager

**文件**：`worktree/names.py`、`worktree/git.py`、`worktree/manager.py`、
`tests/test_worktree_core.py`

- `validate_name(name) -> (flat_slug|None, str)`：字符集/长度/`.`/`..`/`//` 拒绝
- `_git(cwd, *args) -> (code, out, err)`：asyncio 子进程，GBK 回退解码
- `repo_root()` / `is_worktree(path)`（纯 fs：`.git` 文件存在）
- `WorktreeManager(repo_root, cfg)`：
  `ensure/enter/exit/remove/finalize/sweep` + `write_session/read_session`
- ensure：快速恢复 fs 判定；创建走 `worktree add -B` + 初始化（link_dirs/
  .worktreeInclude/hooksPath/.mewcode 配置复制，全 best-effort）
- remove：sleep 100ms → 保护检查 → `worktree remove` + `branch -D`
- sweep：`agent-a<7hex>` 正则 + 超龄 + clean 三层过滤
- session：`.mewcode/worktrees/.session` 读写、失效自清

**测试要点**：

```python
# validate_name：合法/嵌套 → flat_slug；坏名（../..、超长、非法字符）拒绝
# ensure：fake git → 存在即直返不调 git（计数验证）；创建路径 -B 分支名对
# remove：dirty → 拒绝；force → 删；未推送 commit → 拒绝
# sweep：agent-a* 且超龄且 clean → 删；手动名不碰；session 活跃跳过
# session：写读往返；目录失效 → 读返回 None 且文件被清
```

**验证**：`pytest tests/test_worktree_core.py` 全绿（git 调用 mock 化）。

---

## T2 工具三件 + ctx 字段 + role 隔离 + finalize

**文件**：`worktree/tool.py`、`tools/base.py`、`subagent/model.py`、
`subagent/runner.py`、`subagent/manager.py`、`tests/test_worktree_tool.py`

- `WorktreeEnter/Exit/Remove`：ctx.cwd 切换/恢复、.session 写
- ctx 加 `worktree_root`、`worktree` 字段
- `AgentRole.isolation`（""|worktree；非法 → warning + ""）
- `launch_role`：`role.isolation=="worktree"` → `deps.worktree_mgr` 必须非 None
  （否则 launch 报错）；`ensure("agent-a"+uuid7)` → ctx.cwd=wt + env 重建 +
  isolation PromptModule；handle.worktree=path
- `manager._drive` 完成后 `finalize`：clean → 自动删；dirty → 结果附路径

**测试要点**：

```python
# enter → ctx.cwd 变 wt；exit → 复原；嵌套 enter 报错；非 wt exit 报错
# isolation 角色 launch → ctx.cwd 指向 agent-a* 目录、specs 照常过滤
# mgr=None + isolation → launch 错误文本
# finalize：clean → 目录+分支消失；dirty → 保留且 result 含路径
```

**验证**：`pytest tests/test_worktree_tool.py` 全绿。

---

## T3 接线 + config

**文件**：`config.py`、`app.py`、`tests/test_worktree_wiring.py`

- `Config.worktrees` dict（link_dirs/max_age_hours）+ example yaml
- `app.py`：Manager 构建（失败降级 warn）、三工具注册、`ctx` 装配、
  启动 `asyncio.create_task(sweep)`、`.session` 读入恢复提示、
  `build_system` 的 env 改 `build_env_block(ctx.cwd, config)`

**验证**：`pytest` 全量绿 + import 冒烟。

---

## T4 端到端验收

- checklist 逐项过；重点：真 git 仓库下 ensure/enter/exit/remove/sweep 全链路

---

## 进度追踪

| 任务 | 状态 |
|------|------|
| T1 名校验+git+Manager | ☐ |
| T2 工具+隔离+finalize | ☐ |
| T3 接线+config | ☐ |
| T4 端到端验收 | ☐ |
