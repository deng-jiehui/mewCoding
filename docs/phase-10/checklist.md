# MewCode · Phase 10 验收清单（Checklist）

> 手动验收用。全勾后 Phase 10 完成。

## 扫描与启动

- [ ] C-1 启动时 system prompt 含 `# 可用 Skills` 模块（名字+说明，不含正文）
- [ ] C-2 故意写坏一个 user skill 文件 → 启动 warn 行提示，其余 skill 正常
- [ ] C-3 skill 白名单写不存在工具 → 启动 warn + 该 skill 在 `/skills` 中不出现/禁用
- [ ] C-4 项目目录放同名 skill → 覆盖内置（`/skills` 显示项目层来源）

## 激活与执行

- [ ] C-5 `/commit` 走完整流程：模型 git status/diff → 生成提交信息 → 执行 commit
- [ ] C-6 `/review` → 模型开始 review（行为对齐 Phase 9 /review）
- [ ] C-7 `/test` → 独立对话跑测试 → 摘要回流主对话，模型汇报要点
- [ ] C-8 对话中直接说"用 skill commit"→ 模型自主调 `skill` 工具激活
- [ ] C-9 激活后多轮：每轮 SOP 都在 system-reminder 位（观察模型持续遵循）

## 白名单

- [ ] C-10 `/commit` 激活期间模型只能调 run_command（观察工具调用行）
- [ ] C-11 白名单激活期间幻觉调用其他工具 → 被拦回错误
- [ ] C-12 `skill` 工具任何白名单下可用（能在激活态再激活别的）

## 联动与热更新

- [ ] C-13 `/clear` 后：active 清空、白名单复位、专属工具消失（`/skills` 无 `*`）
- [ ] C-14 改 user skill 文件 → 再激活 → 用的是新内容（mtime 热更新）
- [ ] C-15 `/skills` 列出全部 skill：name/desc/mode/来源层 + 激活标记

## 回归

- [ ] C-16 `pytest` 全量通过（含 318 既有测试回归）
- [ ] C-17 fork 内不出现 skill 工具调用（禁嵌套）
- [ ] C-18 spec/plan/task 与实现一致（偏差已回改文档）
