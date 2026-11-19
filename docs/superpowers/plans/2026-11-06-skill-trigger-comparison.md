# T4.2 触发描述对比实施计划

目标：在原 Skill 选择入口上比较当前描述和一个人工候选，分别保存开发选择、验证结果及真实调用，不增加在线路由或改写正文。

## 已确认边界

- 用户通过 HITL 确认采用首轮选择：真实系统提示、Skill 索引和工具 schema 输入，保存模型发出的 skill 调用后停止，不执行工具。
- 沿用 T4.1 的 11 条请求，开发 6 条、验证 5 条；不扩充题库，不使用验证结果选择候选。
- 固定全部五个 builtin Skill 清单、正文、资源、模型及工具。候选只替换两个目标 Skill 的 description，当前版本同分时优先保留。
- 默认每题一次，开发比较 12 个请求；冻结胜出版本后验证当前版本及胜出候选，最多再 10 个请求。当前版本胜出时只验证当前版本，总计 17 次；最大 22 次。真实调用前另行确认范围及费用。
- 本地预设 Provider 只检查接线，不证明模型收益，不据此发布候选。保留现有工作区，不提交、不推送、不使用子 Agent。

## 文件与接口

- `tests/fixtures/skills/evals/trigger_descriptions.json`：一个成对描述候选、修改理由和版本；当前描述始终从已有 Skill 索引读取。
- `scripts/skill_trigger_eval.py`：内部候选加载、请求准备、实际调用评分、分组统计、开发选择和验证调度；复用 build_system、SkillManager.index_text、SkillTool.spec 和 RecordedProvider。
- `tests/test_skill_trigger_eval.py`：纯文本自报、未知及错误调用、正负例与组合、开发选择及同分保留、验证隔离、失败与费用口径、离线 CLI。
- 复用 `scripts/eval_skills.py` 的 source_manifest 和 `scripts/skill_eval_cases.py` 的 load_triggers、JSON 与 hash；不修改生产接口。
- 更新 `tests/fixtures/skills/evals/README.md` 和 phase-15 四份文档，task 仍统一状态／范围／验证／边界。

内部入口为 `prepare_trigger_batch(output, *, config)`、`score_trigger(case, calls, *, complete, catalog)` 和 `run_trigger_comparison(output, provider_factory, *, config)`。prepare 冻结清单、描述、工具和输入 hash；运行目录必须新建。报告记录每个 Skill 的漏触发、误触发与混淆，显式指定和自主选择分开。中断与截断记未知，不按成功或完整负例统计。

开发选择只采用自主请求的集合正确率、漏触发和误触发，显式请求作为不退化检查；结果不完整的候选不能胜出，同分保留原描述。选择在任何验证请求前落盘。验证结果只用于报告与接受／拒绝该候选，不重选其他候选；实际发布仍由研发按结果审阅，未跑真实模型时保留原描述。

## 实施与验证

- [x] 写失败测试，验证评分、开发选择与真实 schema 的请求准备。
- [x] 实现单轮运行与逐请求存档，测试两阶段隔离和未知 usage。
- [x] 运行离线 smoke，提供批次计划；HITL 确认首轮、最多 22 次及费用暂记未知。
- [x] gpt-6.1-terra 17 次均 HTTP 503；经用户明确授权探测／重跑并改用 gpt-6-luna，探测 1 次成功，正式 17 次完成。同分保留当前描述。
- [x] 定向 33 项、全量 884 项回归通过，融合文档并检查 20 个 task 小节格式统一。

组合题首轮与全任务 required 集合不一致，经 HITL 确认保留原规则、分数和选择，补事后阶段解释，两组一致重算、不增模型调用；不能作为重新选择或迁移收益。HTTP 失败批次保留，并补连续三次异常停止及开发不完整跳过验证。
