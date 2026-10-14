# MewCode · Phase 13 规格说明（Spec）——Worktree 隔离

> 目标：主 Agent 与子 Agent 在同一 Git 仓库里并行干活互不干扰——
> 每个隔离单元一个独立工作目录（git worktree），共享版本库、各自分支。
> 全程不 chdir，cwd 作为显式参数传进每次工具调用。

## 范围

**做**：worktree 生命周期（创建/快速恢复/进入/退出/删除）、目录名严格校验、
flatSlug 扁平化、创建后环境初始化（best-effort）、`isolation: worktree` 角色隔离、
退出变更保护、启动异步清扫、`.worktreeInclude`、`.session` 状态、
`worktree_enter/exit/remove` 三件工具。

**不做**：worktree 间合并策略（交上层 git merge）、跨目录代码同步、多 Agent 编排。

## 功能需求

### FR-1 目录名与 flatSlug

- 输入校验：`^[A-Za-z0-9][\w./-]{0,63}$`；逐段检查不得为 `.`/`..`；
  拒绝 `//`、首尾 `/`——LLM 输入触发不了路径遍历
- **flatSlug**：`/` → `+` 得 `flat_slug`，用作目录名与分支名
  （Git 分支 `/` 是命名空间分隔符，嵌套名会撞 D/F 冲突）
- 落位 `.mewcode/worktrees/<flat_slug>/`；分支 `wt/<flat_slug>`
- 首次创建幂等写 `.git/info/exclude`（不碰用户 `.gitignore`）

### FR-2 生命周期

| 操作 | 语义 |
|---|---|
| `ensure(name)` | 目录存在 + `.git` 文件在 → **纯 fs 直返，零 git 调用**；否则 `git worktree add -B wt/<slug>`（-B 重置孤儿分支）+ 初始化 |
| `enter(ctx, name)` | ensure → `ctx.cwd/ctx.worktree=wt`、`ctx.worktree_root=原cwd`；已在 worktree → 报错（不嵌套） |
| `exit(ctx)` | 恢复 `ctx.cwd=ctx.worktree_root`、清标记；不在 worktree → 报错 |
| `remove(name, force=False)` | 默认拒绝：有未提交变更 / 有未推送 commit；force 或干净 → `git worktree remove` + 删 `wt/<slug>` 分支；**remove 前 sleep 100ms**（lockfile 竞态经验值） |

- `ensure` 的快速恢复只认文件系统信号，目录在就当可用（同一个 SubAgent 反复进同一 worktree 的场景 git 调用是大头）。
- Manager 构建失败（非 git 仓库/无 git）→ 返回错误，装配降级 `worktree_mgr=None` 不阻塞启动；`isolation: worktree` 调用回错误文本。

### FR-3 创建后初始化（全部 best-effort，失败仅 stderr 警告）

1. **软链大型依赖目录**：`worktrees.link_dirs` 配置的目录在主仓存在 → 链接进 wt
   （`os.symlink` → Windows 失败回落 `mklink /J` junction → 仍失败跳过警告）
2. **`.worktreeInclude`**：仓库根可选文件，逐行相对路径/glob → 从主仓复制进 wt；
   文件缺失 → 跳过本步骤不报错
3. **git hooks**：wt 内 `git config core.hooksPath` 指向主仓已配置的 hooks 路径
   （主仓有自定义才设，默认共享 commondir 无需动作）
4. **本地配置复制**：`.worktreeInclude` 已覆盖通用场景；`.mewcode/` 下用户配置
   （hooks.local.yaml、rules.local.yaml）按默认名单复制

### FR-4 子 Agent `isolation: worktree`

- frontmatter `isolation: worktree`；缺省 `""`（不隔离，不破坏既有定义）；非法值 warning + fallback ""
- `launch_role` 时：`ensure("agent-a" + uuid7hex)` → 子 `ctx.cwd=wt`、
  env block 以 wt 构建、注入 `PromptModule("agent:isolation", 路径说明)`；
  `deps.worktree_mgr=None` → launch 返回错误（降级语义）
- **完成后 finalize**：`git -C wt status --porcelain` 空 → `git worktree remove` + 删分支（干净不残留）；
  有变更 → 保留并把 wt 路径写进结果文本

### FR-5 变更保护与清扫

- `remove` 保护：`status --porcelain` 非空 → 拒绝；`rev-list main..wt/<slug>` 有提交 → 拒绝（未推送）
- `sweep()` 三层过滤，只删同时满足的：
  1. 目录名匹配 `^agent-a[0-9a-f]{7}$`（只清自动建的，不碰用户手动 worktree）
  2. 存活超 `max_age_hours`（mtime）
  3. clean 且无未推送 commit
- 触发时机：**启动时异步跑一次**（不阻塞主流程），无周期 loop
- `.session` 文件：enter/exit 时写 `.mewcode/worktrees/.session` 记当前 wt；
  启动时读——目录失效自动清空文件；session 指向的活跃 wt 免于 sweep

### FR-6 工具（主 Agent 可调用，非系统工具）

```
worktree_enter(name)   # ensure + 切 ctx.cwd；已在 worktree → 报错
worktree_exit()        # 恢复 ctx.cwd；不在 worktree → 报错
worktree_remove(name, force=false)  # FR-5 保护语义
```

- `is_system_tool=False`、`read_only=False`；子 Agent allowed 过滤照常生效
- ctx 新增字段：`worktree_root`、`worktree`（当前 wt 路径或 None）

### FR-7 env 块跟随 cwd

`ask()` 的 `build_system(..., env=build_env_block(ctx.cwd, config))`——
主 Agent enter 后系统提示 cwd 即为 wt 路径（绝对路径 key 的缓存天然隔离，
无需切换时清缓存）。

### FR-8 配置

```yaml
worktrees:
  link_dirs: [node_modules]     # 软链名单（缺省空）
  max_age_hours: 24             # sweep 阈值，缺省 24
```

## 非功能需求

- git 调用走 asyncio 子进程，不阻塞 loop；Manager 内 asyncio.Lock 串行化变更操作
- 所有 fs/git 失败降级为警告文本或 ToolResult 错误，绝不崩主流程
- Windows 兼容：symlink 特权缺失回落 junction，路径全 pathlib

## 边界场景

| 场景 | 行为 |
|---|---|
| 非 git 仓库 | Manager 构建失败 → mgr=None，isolation 调用报错 |
| 目录已存在且是 wt | 快速恢复直返 |
| 孤儿分支 `wt/x` 残留 | `-B` 重置，create 不失败 |
| 删除有变更 | 拒绝并列出 status 摘要；force 才删 |
| sweep 遇 session 活跃 wt | 跳过 |
| 子 agent 干净跑完 | wt+分支自动删，结果附「已清理」 |
