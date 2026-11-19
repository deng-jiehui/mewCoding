# 最小闭环候选：第二步

**状态**：2026-11-08 已完成独立候选、本地接线检查及恢复投递旧题的一次真实开发筛选，未采用为默认版本。真实运行仅覆盖 regression-fix；failure-triage 尚无本候选的真实效果数据。

**范围**：候选位于 [minimal-loop-candidate](../../tests/fixtures/skills/evals/minimal-loop-candidate/)，以当前 builtin 为基线，只改两个 SKILL.md 的正文。frontmatter、触发描述、模式、准备配置、脚本及所有参考资源与基线一致；T4.4 候选独立保留。版本及资源指纹见 [adoption.json](../../tests/fixtures/skills/evals/minimal-loop-candidate/adoption.json)。

| 候选 | 行动顺序的调整 | 对应的旧轨迹问题 |
| --- | --- | --- |
| [regression-fix](../../tests/fixtures/skills/evals/minimal-loop-candidate/regression-fix/SKILL.md) | 已知路径直接读，定位后收窄范围；复用有效失败依据；修改与回归准备好后优先执行验证；目标、保留行为与范围确认后交付 | 分页定位分散；恢复题验证滞后；CSV 通过后继续清缓存 |
| [failure-triage](../../tests/fixtures/skills/evals/minimal-loop-candidate/failure-triage/SKILL.md) | 已有事实 → 影响结论的缺口 → 最小区分性探测 → 有边界的结论；探测缺少目标输出时先修正执行表达 | 缓存题多轮寻找材料；舍入题命令返回成功但缺少实际观察 |

两个正文均取消固定过程表和重复长说明。参考入口直接指向相关文件，不要求先读索引；参考内容本身没有改动。新增探测仍由事实缺口决定，原有有效验证可以复用，代码或条件变化后重验受影响部分。归因依据见 [开销分析](skill-cost-analysis.md)。

| 核心正文 | 当前默认字符数 | 候选字符数 | 字符数下降 |
| --- | --- | --- | --- |
| regression-fix | 2404 | 974 | 59.5% |
| failure-triage | 2648 | 911 | 65.6% |

字符数仅统计 frontmatter 后的正文，不包含动态准备和资源路径。字数下降是产物变化，不代表请求 token、交付质量或任务用时已经改善。

**验证**：逐字节核对每个 Skill 仅 SKILL.md 不同，frontmatter 完全一致，其他资源无变化；两份候选均可扫描、加载、渲染参数，直接参考链接有效。用本地可控 Provider 分别驱动现有 run_one、AgentLoop、权限与准备链路，各两轮，确认候选版本进入原 Reminder、准备执行一次、任务目录外参考读取成功。预设响应仅验证接线，不证明模型自主遵循。既有加载、管理、接线回归为 50 passed（2.30 秒），新增真实模型请求为 0。详细记录见 [candidate-check.json](../../.mewcode/evals/phase15-minimal-loop-candidate-local-20261108/candidate-check.json) 与 [verification.json](../../.mewcode/evals/phase15-minimal-loop-candidate-local-20261108/verification.json)。

**比较口径**：以“问题是否解决”为主指标，根据预算内最终补丁的目标行为、原有保留行为及修改范围，由独立外部检查确认。Agent 自行验证与完整交付单独记录，请求数和 token 为次级指标。不能把达到上限或缺少最终答复直接等同于补丁功能失败；外部事后通过也不补记为 Agent 当时已验证。

**真实筛选**：按用户授权仅新跑恢复投递题候选，复用历史两组。三组最终补丁均通过八项外部行为与范围检查，主指标没有差异。新候选 gpt-6-luna 实际调用 14 次，总 token 362854；第 9 轮实际执行新增回归 2 项和原检查 1 项，第 11 轮调整中断位置后，第 12 轮重验通过并最终交付。旧默认为 15 次／471305 token，补丁通过但未自行完成修复后验证及交付；旧无 Skill 为 12 次／289646 token，验证与交付均完成。因此候选相对旧默认改善了验证和收尾，尚未证明解决率优于无 Skill。用量分别少 23.0%、多 25.3%，仅作次级开销参照；费用未知，未自动重跑。

**边界**：候选未进入默认扫描目录。相比历史批次，实际源码指纹显示搜索工具已经增加 `.mewcode` 排除规则，评测代码也有变化，因此上述数字仅作历史参照，不能全部归因候选正文。初始预览漏列搜索文件差异，真实批次报告已补齐。当前 T4.4 CLI 仍指向原 iteration-candidate；后续运行必须显式指定候选。此次为旧题单次开发筛选；采用依据优先看解决率、需求覆盖和保留行为，再看验证及交付，同等质量下再比较开销。原 token 比值不高于 0.80 调整为次级优化目标，不作为解决能力改善的必要条件。目前未据此采用，轨迹、结果及复核见 [本次报告](../../.mewcode/evals/phase15-minimal-loop-recovery-real-20261108/report.md)。

**后续**：针对诊断任务缺失的状态边界，已另建 state-coverage-v1 候选并评估缓存、舍入旧题，不改写本版本结果；改动、改善及残留缺口见 [状态边界评估](skill-state-coverage.md)。
