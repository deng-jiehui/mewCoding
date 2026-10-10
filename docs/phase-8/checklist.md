# MewCode · Phase 8 验收清单（Checklist）

> 手动验收用。全勾后 Phase 8 完成。

## 指令文件

- [ ] C-1 项目根 `MEWCODE.md` 内容影响模型行为（如写"所有注释用中文"→ 新会话生成代码遵守）
- [ ] C-2 `./.mewcode/MEWCODE.md` 与 `~/.mewcode/MEWCODE.md` 同样生效且按优先级排序
- [ ] C-3 `@docs/style.md` 行被内联展开；`@../../etc/passwd` 被拦截附注
- [ ] C-4 循环引用 a↔b 不死循环，附注跳过

## 会话存档

- [ ] C-5 正常对话几轮 → `.mewcode/sessions/*.jsonl` 逐行增长
- [ ] C-6 `/resume` 列表显示 id/时间/消息数/标题
- [ ] C-7 `/resume N` 恢复后模型记得上次聊了什么（问"我们刚才在做什么"）
- [ ] C-8 恢复含工具调用的会话 → 不发 API 400（悬空配对已截断）
- [ ] C-9 手动改坏一行 JSONL → resume 跳过该行不炸
- [ ] C-10 >30 天旧会话文件启动后被删除
- [ ] C-11 压缩过的会话 resume → 读到的是压缩后状态（snapshot 生效）

## 自动笔记

- [ ] C-12 对话中说"我以后回复都要用中文" → 完成后 `~/.mewcode/memory/` 出现 user 类笔记
- [ ] C-13 纠正模型一次（"不对，应该用 xxx 库"）→ 出现 feedback 类笔记
- [ ] C-14 项目级知识 → `.mewcode/memory/` 出现 project 类笔记
- [ ] C-15 `MEMORY.md` 索引与目录文件一致；`/memory` 能看两份索引
- [ ] C-16 新会话再问相关问题 → 模型表现出"记得"（索引已注入）
- [ ] C-17 笔记更新期间会话可继续输入不被阻塞（后台任务）

## 回归与边界

- [ ] C-18 `memory_enabled: false` → 笔记不产生；`session_persist: false` → 无 jsonl
- [ ] C-19 `/clear` 后旧会话文件仍在可 resume，新会话写新文件
- [ ] C-20 `pytest` 全量通过（含 249 既有测试回归）
- [ ] C-21 `.mewcode/sessions/`、`.mewcode/memory/` 已 gitignore；`MEWCODE.md` 可入库
- [ ] C-22 spec/plan/task 与实现一致（偏差已回改文档）
