# MewCode · Phase 9 验收清单（Checklist）

> 手动验收用。全勾后 Phase 9 完成。

## 注册与解析

- [ ] C-1 `/HELP`、`/Help` 大小写不敏感命中
- [ ] C-2 `/xxx` 未知命令 → `未知命令 /xxx，输入 /help 查看可用命令`
- [ ] C-3 空输入 / 单独 `/` → 无响应不报错
- [ ] C-4 注册表故意撞名 → 启动 stderr 报错 + 非零退出（不改代码可用测试验证）

## 命令行为

- [ ] C-5 `/help` 列出全部非隐藏命令与用法
- [ ] C-6 `/compact` 触发压缩并显示事件行
- [ ] C-7 `/clear` 清空历史 + 新 session 文件（旧档可 `/session` 找回）
- [ ] C-8 `/plan` → 状态栏 `[PLAN]`；`/do` → `[DEFAULT]`
- [ ] C-9 `/session` 列表 → `/session 1` 恢复上次会话
- [ ] C-10 `/memory` 显示双域索引
- [ ] C-11 `/permission strict` 切换 + 状态栏同步；`/permission` 无参显示当前
- [ ] C-12 `/status` 显示模型/会话 id/消息数/token 估算
- [ ] C-13 `/review` 无参 → 提示词进对话，模型开始 review 未提交改动
- [ ] C-14 `/review src/x.py` → 提示词含目标路径

## 补全与交互

- [ ] C-15 输 `/he` 按 Tab → 补成 `/help`；输 `/p` Tab → 弹 plan/permission 候选菜单
- [ ] C-16 隐藏命令不进补全候选（手动输可执行）
- [ ] C-17 命令不残留在对话历史里（`/xxx` 后问"我刚输入了什么"→ 模型不知道命令本身）

## 回归

- [ ] C-18 `pytest` 全量通过（含 292 既有测试回归）
- [ ] C-19 `/mode`、`/resume`、`/quit` 旧别名仍可用
- [ ] C-20 spec/plan/task 与实现一致（偏差已回改文档）
