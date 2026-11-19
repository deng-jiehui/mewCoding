# T3.2 Skill 版本与使用记录实施计划

目标：沿现有 Skill、工具执行和 SessionStore JSONL 记录真实使用版本，不新增模型工具或证据副本。

## 类型与归属

- `Skill` 保存 `content_hash`、`resource_hashes`、`activation_id`；加载器只读一次正文与 schema，准备结果不进入版本。
- `skills/version.py` 负责按相对路径排序的 SHA-256；单文件不纳入相邻 Skill，目录式纳入入口、参考、脚本和专属工具，忽略缓存与运行结果。
- `ToolContext.tool_observers` 是可选的通用执行观察回调；`ToolRegistry` 在原权限之后报告实际开始，在结束时报告结果及未执行的拒绝，不依赖 Skill 类型。
- `skills/tracking.py` 负责把这些观察关联到 Skill 激活实例；参考读取只记已观察路径和分段范围，脚本版本与激活版本分开，未知身份不伪造。
- `SessionStore.record_event(row)` 在原 JSONL 追加非消息记录，加载和压缩不将记录送入模型。输出与正文仍由原工具结果、证据保存。
- `SkillManager.activate(..., origin="internal")` 增加仅内部来源字段；原 skill 工具标 tool，斜杠标 slash，不将来源字段暴露成模型参数。

## 实施顺序

1. 先写版本覆盖、缓存排除、单文件兼容的失败测试，运行确认缺口，再实现版本加载。
2. 写激活、准备、实际参考读取、脚本、拒绝及 JSONL 的失败测试，再接工具观察与记录。
3. 主 Agent 使用其会话记录；Skill fork 使用子会话并明确关联父激活，不把普通子 Agent 的调用记作父 Skill 使用。
4. 保留普通命令原证据，只确认直接、可解析的 Skill 脚本；包装器、多命令、变量、目录切换标未确认。
5. 检查同版本多次激活、热更新前后 hash、资源变化、准备输出不影响版本、取消与记录失败，以及无 Skill 的旧路径。
6. 运行定向及必要全量回归，同步 phase-15 的 task、spec、plan、checklist。T3.3 单项退出与 T3.4 综合验收不提前标完成。

## 约束

不调用付费模型，不提交或推送，不修改无关工作区内容。使用预设 Provider 的测试仅证明接线。hash 是观察版本，不承诺对任意 shell 或运行时依赖实现完整重放。
