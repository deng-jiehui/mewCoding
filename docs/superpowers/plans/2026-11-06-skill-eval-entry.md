# T4.1 样例划分与本地评测入口实施计划

目标：提供可复核的有无 Skill 两组运行入口，完成本地接线验证；不启动付费模型评测。

## 文件与归属

- `tests/fixtures/skills/evals/cases.json`：两个 Skill 各两道开发题、一道验证题，固定任务、初始文件、允许修改范围和判定定义。
- `tests/fixtures/skills/evals/triggers.json`：触发正例、近似负例、组合请求及显式指定，固定开发／验证划分。
- `tests/fixtures/skills/evals/repair_oracle.py`：仅由外部运行器执行的行为验收，不复制到 Agent 工作目录。
- `tests/fixtures/skills/evals/smoke.json`：公开开发题的预设本地响应，只验证接线，不为验证题提供预设答案。
- `scripts/skill_eval_cases.py`：内部 `SkillEvalCase`、数据加载、指纹、独立工作区初始化和外部评分。
- `scripts/skill_eval_recording.py`：Provider 包装，逐请求记录真实返回的 usage、失败与耗时；费用只接受明确的费率和来源。
- `scripts/eval_skills.py`：两组调度、本地预设 Provider、命令行和汇总。复用原 AgentLoop、SkillManager、Compactor、StateTracker、权限、证据和 JSONL，不修改生产接口。
- `tests/test_eval_skills.py`：数据划分、初始缺陷、两组隔离、真实工具修改与证据评分、异常和 usage 边界。

## 接口与口径

- `load_cases(split=None)` 和 `load_triggers()` 只读取固定样例；运行报告保留样例与判定脚本 SHA-256。
- `run_comparison(output, provider_factory, *, config, cases, repeats=1)` 为本地或后续获授权的 Provider 提供两组入口；每题、每组、每次运行均创建独立临时仓库与 Conversation。
- 修复以外部目标断言、保留行为和逐文件修改范围评分，不采信模型自报通过。
- 诊断要求固定类别与既有 evidence_id，核对引用的原工具、命令、退出码和必要观察。标准化命令有明确题目约定；等价但无法自动识别的探测标未验证，文字解释存档供人工复核。
- baseline 使用通用工具；skill 组固定加载目标 Skill，准备耗时计入运行且单列。两组其余配置一致，均不开放子 Agent 工具；摘要与重试使用同一记录 Provider，不能漏算实际调用。
- 缺失 usage 或中断调用标未知；费用无完整费率或来源时为 null，零成功的每成功任务 token 为 null，不输出伪 p95。

## 实施与验证

- [x] 先写数据与运行接口的失败测试，再补固定样例、外部判定和加载器。
- [x] 两组隔离、成功／失败／缺失及中断 usage 的检查通过；补摘要消费 Done 边界、缓存和完整费率检查。
- [x] 开发题本地 smoke 四次通过，核对实际文件、4 份原 JSONL、16 条工具证据、报告及费用边界。
- [x] 定向 20 项及全量 871 项检查通过，融合更新 phase-15 的 task、spec、plan 和 checklist。

不联网、不调用付费模型，不提交或推送，不清理当前工作区。验证题不用于预设响应或 Skill 调优，本地 smoke 数据不作为模型收益。
