# MewCode · Phase 13 实施计划（Plan）——Worktree 隔离

> 按 [spec.md](spec.md) 落地。决策表（对齐参考实现）见下。

## 关键决策

| 决策点 | 选择 | 理由 |
|---|---|---|
| cwd 传递 | ctx.cwd 显式字段，零 chdir | Tool 签名不变；缓存按绝对路径 key 天然隔离 |
| 嵌套 slug | `/`→`+` flatSlug | Git 分支 `/` 是命名空间分隔符，撞 D/F 冲突 |
| 快速恢复 | 目录+`.git` 文件存在即直返，零 git | 同 SubAgent 反复进同一 wt，fs 3ms vs git 秒级 |
| 建分支 | `-B` 非 `-b` | 孤儿分支残留不阻塞重建 |
| 初始化失败 | 仅 stderr 警告 | best-effort，失败 ≠ 不可用 |
| remove 前 | sleep 100ms | git lockfile 竞态经验值 |
| 清扫 | 启动时异步跑一次 | 不阻塞；与 session.CleanExpired 同款 |
| `.worktreeInclude` 缺失 | 跳过不报错 | 大多数项目没有 |
| isolation 缺省 | `""` | 不破坏既有角色定义 |
| 临时命名 | `agent-a<7hex>` | sweep 正则精确匹配，不误伤 |
| Manager 锁 | asyncio.Lock | 操作粒度大、争用低 |
| session 状态 | `.session` 文件，失效自清 | 活跃 wt 免于 sweep + resume 语义 |

## 模块拆分

```
src/mewcode/worktree/
├── __init__.py
├── names.py    # validate_name → (flat_slug|None, err)；无 IO
├── git.py      # _git() asyncio 子进程 + repo_root/is_worktree/status/dirty/ahead
├── manager.py  # WorktreeManager：ensure/enter/exit/remove/finalize/sweep/session
└── tool.py     # WorktreeEnter/Exit/Remove 三件
```

接线点：`tools/base.py`（ctx.worktree/worktree_root）、`subagent/model.py`
（isolation 字段）、`subagent/runner.py`（launch_role 隔离分支 + finalize）、
`subagent/manager.py`（_drive 后 finalize）、`commands/builtins.py` 不动
（`/tasks` 结果含 wt 路径即可）、`app.py`（装配 + 启动 sweep + env 跟随 cwd）、
`config.py`（worktrees dict）。

## 关键流程

```
worktree_enter("feat/x")                    # 主 Agent
  └→ validate → flat="feat+x" → ensure → ctx.cwd=wt → .session 写

agent(subagent_type="explore-wt")           # isolation 角色
  └→ launch_role → ensure("agent-a7f3c1e") → ctx.cwd=wt + isolation module
      └→ run_once → finalize：clean → remove+删分支；dirty → 保留+路径回结果
```

## 风险与对策

| 风险 | 对策 |
|---|---|
| 非 git 仓库 | Manager 构建失败降级 None，不阻塞启动 |
| Windows symlink 特权 | os.symlink → mklink /J → 跳过警告 |
| wt 内跑 git 命令需 -C | 全部 `_git(wt_path, ...)` 显式 cwd |
| sweep 误删用户 worktree | 仅匹配 `agent-a<7hex>` 正则 |
| enter 后 sandbox | wt 在仓库内 ⊂ 原 cwd，路径沙箱天然通过 |

## 任务切分

- T1：`names.py` + `git.py` + `manager.py`（生命周期纯逻辑+git 封装）
- T2：`tool.py` 三件 + ctx 字段 + role.isolation + runner finalize
- T3：app 接线（装配/降级/启动 sweep/env 跟随/.session）+ config
- T4：端到端验收
