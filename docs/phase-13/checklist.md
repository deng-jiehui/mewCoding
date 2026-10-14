# MewCode · Phase 13 验收清单（Checklist）

> 手动验收。前提：在 git 仓库里跑 mewcode。

## C-1 名校验与扁平化

- [ ] `worktree_enter("../etc")` → 拒绝；`worktree_enter("a/b")` → 建成 `a+b` 目录、`wt/a+b` 分支
- [ ] `worktree_enter` 超长名/非法字符 → 报错不进 git

## C-2 生命周期

- [ ] `worktree_enter("t1")` → `.mewcode/worktrees/t1/` 出现、`.git/info/exclude` 写入
- [ ] 再次 enter 同名 → 秒返（零 git 调用，快速恢复）
- [ ] `worktree_exit` → cwd 恢复主仓
- [ ] enter 后跑 `git status`（在 wt 里）→ 显示 `wt/t1` 分支
- [ ] `worktree_remove("t1")` 干净 → 删除；在里面改个文件再删 → 拒绝并列 status 摘要
- [ ] 在 wt 里 commit 一笔再删 → 拒绝（未推送）

## C-3 环境初始化（best-effort）

- [ ] `worktrees.link_dirs: [node_modules]` 且主仓有 node_modules → wt 里是链接（Windows junction）
- [ ] 根目录写 `.worktreeInclude`（一行 `.env`）+ 主仓有 .env → wt 里出现该文件
- [ ] 无 `.worktreeInclude` → 无报错

## C-4 子 Agent 隔离

- [ ] 角色 `isolation: worktree` → 调用后 `.mewcode/worktrees/agent-a???????` 创建
- [ ] 子 agent 在里面写文件 → 完成后 clean 检查；纯探索（无改动）→ wt 自动删
- [ ] 子 agent 改了文件 → wt 保留、结果含路径；`/tasks tN` 可见

## C-5 清扫

- [ ] 手动建 `agent-adead01` 老目录（touch 成 25h+）→ 重启 mewcode → 被清
- [ ] 手动建的 `mywork/` 同名位置 → 不被 sweep 碰
- [ ] 当前 enter 的 wt（.session 指向）→ 超龄也不被清

## C-6 降级与回归

- [ ] 非 git 目录启动 → warning 一行、不阻塞；isolation 角色调用 → 错误文本回流
- [ ] `pytest` 全量绿；无 worktrees 配置正常跑
