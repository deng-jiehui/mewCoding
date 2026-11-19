# Skill 本地对照入口（T4.1）

> 根目录 cases.json 与下文历史示例对应 V1，原数据保持不变。新版五题位于 v2/，中等三题、困难两题；真实任务 CLI 已默认 V2，旧实验必须显式 --suite v1。新版入口、事实评分边界与本批授权见[新版设计及运行说明](../../../../docs/phase-15/evaluation-v2.md)。

```powershell
# V2 离线计划；不创建模型
.venv/Scripts/python.exe scripts/skill_task_eval.py --suite v2 --max-calls 15 --max-response-tokens 3072 --output .mewcode/evals/v2-preview
```

本目录用于冻结题目和评分规则。T4.1 只交付本地运行框架，不调用真实模型，也不据此报告 Skill 的效果提升。生产 AgentLoop、Skill、权限、证据和会话接口均保持原实现。

## 固定输入

| Skill | 开发题 | 预留验证题 |
| --- | --- | --- |
| regression-fix | `repair-alias`：旧参数映射；`repair-threshold`：运费边界 | `repair-zero-retries` |
| failure-triage | `triage-cwd`：执行目录；`triage-order`：断言预期 | `triage-product` |

六道题的任务文件、允许修改清单和判定定义在 `cases.json`。两个修复开发场景与已有公开材料有交集，不能称为未见题。验证题只做确定性样例与判定器检查，不为其提供预设回答，也不据此调优 Skill。

`triggers.json` 另有 11 条请求，开发 6 条、验证 5 条，包含正例、近似负例、组合请求及显式指定。`required` 是必须激活集合，`allowed` 是允许集合，`forbidden` 是禁止集合；显式指定与自主选择分开记录。T4.2 已完成首轮描述比较，方法和结果见下节；T4.1 的任务执行框架与固定加载实验仍独立。

## 离线运行

在项目根目录执行：

```powershell
# 只列样例与指纹，不创建 Provider
.venv/Scripts/python.exe scripts/eval_skills.py

# 两道公开开发题 × 有无 Skill 两组，四次本地运行
.venv/Scripts/python.exe scripts/eval_skills.py --smoke

# 指定一个尚不存在的批次目录
.venv/Scripts/python.exe scripts/eval_skills.py --smoke --output .mewcode/evals/my-skill-smoke

# 检查运行器与评分边界
.venv/Scripts/python.exe -m pytest tests/test_eval_skills.py -q
```

CLI 不读取项目模型凭据，不创建远程 Provider；无 `--smoke` 时只输出数据清单。批次目录必须新建，已有目录报错，避免覆盖旧结果。不会提交或修改当前开发项目的产品文件；样例初始化提交仅发生在新建的任务副本中。

本地预设 Provider 对两组采用相同动作，只支持 `repair-alias` 和 `triage-cwd`。读取、命令、编辑、评分和 evidence_id 来自真实运行；动作选择、诊断类别及合成 usage 来自 `smoke.json` 和本地响应。报告标为 `local-scripted`、`synthetic-fixture`，费用为 null；通过四次只能证明接线可运行。

## 两组运行与产物

`run_comparison(output, provider_factory, *, config, cases, repeats=1, max_calls=None, rates=None)` 为评测内部 Python 入口。每题、每组、每次重复都创建独立 Git 仓库、Conversation、SessionStore 和 StateTracker；两组使用相同初始文件、系统提示构建、通用工具、permissive 权限、压缩配置与循环上限。该权限仍经过原沙箱和黑名单。

baseline 不加载 Skill；skill 组在请求前固定激活目标 Skill，复用原 Reminder、准备和按需参考。两组第一版都不开放子 Agent 工具，固定加载不代表自主触发正确。通用自动记忆注入关闭，避免本机历史污染任务条件。

每个批次包含：

- `manifest.json`：源码与题目指纹、模型非敏感配置、最大调用数和划分；不保存 api_key。
- `runs.json`、`comparison.json`、`comparison.md`：逐次结果、按 Skill 和组汇总、配对差异。
- `<题目>/<重复-组>/requests.jsonl`：全部模型请求、工具 schema、响应、原始 usage、异常和耗时；摘要与重试经过同一记录器。
- 同目录的 `events.jsonl`、`answer.md`、`result.json`：实际事件、最终回答、外部评分、修改文件、准备和激活耗时。
- 同目录的 `workspace/`：可检查的最终文件及原 `.mewcode/sessions/`、`context/` 存档；不另造生产证据库。

`elapsed_seconds` 包含任务副本初始化到外部评分的总耗时；`execution_seconds` 截止 Agent 结束，含初始化与激活，不含外部评分。`activation_seconds` 记录完整激活，`preparation_seconds` 和 `preparation_runs` 单列沿原工具观察接口采集的准备命令执行耗时，不把两者相加后再次计入总耗时。

## 外部判定与统计

修复题由评测侧 `repair_oracle.py` 在独立进程加载实际候选，逐项检查目标和保留行为，并对初始与最终文件进行 hash 对比；越过允许清单也判未通过。判定脚本和预设补丁不会复制到任务目录，模型自述“通过”不能代替断言。首个编辑快照在第一个实际工具操作产生文件变化后截取，于任务目录外保存 `first-candidate/` 和 `first-candidate.json`；保留旧文件名与 `first_candidate` 字段，新增 `initial_edit_snapshot` 和 `repair_attempt_boundary=false`。原判定器检查该副本，结果不反馈给模型。快照不代表完整修复尝试，不统计首次修复成功率；没有快照时保留 null 并单列缺失数。

诊断题要求读取固定约定、成对探测，再输出类别、引用和解释。评分器从原 EvidenceStore 核对真实引用、读取内容、标准化命令、退出码及必要标准输出；预期失败的探测证据同样可以支持诊断，不要求其退出码为 0。正确类别但缺少必要证据标为 `unverified`，明确未知标为 `unknown`，证据齐备而类别错误标为 `incorrect`；解释保留供人工复核。等价但未被自动识别的探测不直接判定根因为错，需要人工复核。

缺失或中断调用的 usage 标未知；部分可见用量另存 `observed_tokens`，不当作完整总量。OpenAI 缓存 token 已包含在输入内，Anthropic 缓存读写另计，不重复相加。费率必须同时给出每百万普通输入、输出、缓存读取、缓存写入的价格、币种和来源，否则不计算费用；本地合成 usage 禁止计算模型费用。

成功比例附分子、分母；全部试验 token 除以成功数才是每成功任务 token。零成功或任一调用用量不完整时该值为 null；不混合两个 Skill，不输出小样本 p95 或显著性结论。上限按实际 Provider.stream 次数计，包含摘要和重试；拒绝新增调用不算一次已发生的模型调用。各真实批次的题量、重复和费用需单独授权；T4.3 入口见下节，T4.4 经验迁移另行验证。

## T4.3 完整任务对照

`scripts/skill_task_eval.py` 只负责计划与真实 Provider 的装配，沿用 `eval_skills.run_comparison`。默认准备两道验证题的四任务计划，不读凭据；只有 `--real` 才读取模型配置。用户已确认本轮 gpt-6-luna、每题一次、每任务最多十次模型请求，包含摘要和重试，最多四十次，不自动补跑，费用暂记未知。

```powershell
# 离线计划，不创建 Provider；目录必须尚不存在
.venv/Scripts/python.exe scripts/skill_task_eval.py --suite v1 --output .mewcode/evals/task-preview

# 真实调用须有本批授权；不修改项目默认模型
.venv/Scripts/python.exe scripts/skill_task_eval.py --suite v1 --real --model gpt-6-luna --split validation --repeats 1 --max-calls 10 --max-response-tokens 1536 --output .mewcode/evals/task-real

# 只解释已有诊断结果，不读取模型配置，不改原成绩或调用模型
.venv/Scripts/python.exe scripts/skill_task_eval.py --supplement .mewcode/evals/task-real

.venv/Scripts/python.exe -m pytest tests/test_skill_task_eval.py tests/test_skill_task_reporting.py tests/test_eval_skills.py tests/test_skill_trigger_eval.py -q
```

两组执行顺序按题目和重复序号交替：本轮修复 baseline→skill，诊断 skill→baseline。`plan.json` 在运行前固定题目指纹、模型、组数与请求上限；`manifest.json` 同时固定源码及资源。真实请求显式发送输出上限，每次独享并关闭连接；过滤、截断或结束状态不明会中止任务，接口错误后停止批次，保留未完成配对，不能当成零差异。

工具观察复用既有 `ToolContext.tool_observers`，原正文和工具结果不变。`metrics` 记录全部工具尝试，包含 Skill 准备；`preparation_runs` 另列准备成本。未实际启动且返回错误的调用计入 `invalid_tool_calls`，其他工具错误另列，非零退出码的有效探测不自动算无效。任务文件未变时重复相同命令只作重复观察统计，不认定为浪费。诊断期间的文件变化逐次记录，即使后来恢复原字节，也不能通过“只诊断”的范围检查。

`elapsed_seconds` 保留从初始化到最终评分的完整墙钟时间；`agent_seconds` 在评分前执行耗时基础上扣除首个编辑快照的外部判定耗时，准备与注入成本保留。报告分开列最终通过、目标与保留断言、首个编辑快照、诊断类别及证据支持、文件修改、调用和 token。每个 Skill 每组只有一道验证题，不估计稳定成功率，也不把总体差异单独归因于正文、准备或参考资料。新的离线分项入口为 `scripts/skill_eval_assessment.py`，输出须在原批次之外；只解释已有轨迹，不调用模型或更改原成绩，机制与反例仍需人工复核。

正式任务 CLI 现在默认 `--diagnostic-policy dimensions`，迁移运行器也显式使用 `diagnostic-dimensions-v2`。诊断类别只作描述，运行输出支持多行 Python 字面量和嵌套 stdout；引用完整可读取且交付符合时，`accepted=null`、`acceptance_status=needs_manual_review`，机制与事实充分性仍待人工判断。引用或交付有明确缺陷记 failed，保留其他观察。报告分列通过、失败、待审；含待审任务不计算成功率、每成功任务 token 或验收差值。修复题仍使用原外部判定。

历史 `score_triage` 及规则保持不变。`--diagnostic-policy frozen` 可复现原诊断口径；底层 `run_one`／`run_comparison` 省略参数也沿用 frozen，新的调用需显式传 `diagnostic_policy="dimensions"`。旧 smoke 继续验证原固定规则接线。计划、manifest 和逐任务结果明确记录口径，旧轨迹离线复核只写入新目录；本次本地修复没有授权真实模型重跑。

诊断评分先保存类别，再检查引用与必要观察，分别输出 `category_correct` 和 `evidence_valid`；类别无法解析为 null，汇总计入 `category_unverified`。总验收仍要求两项通过及范围符合。补充入口校验题目指纹、读取原回答和 EvidenceStore，并确认行为验收没有变化，只新增 `diagnostic-supplement.json/md`，记录原报告 hash，不写回原始报告、逐次结果或轨迹。2026-11-06 批次两组类别均 1/1，证据 baseline 1/1、Skill 0/1，原总验收分别 1/1、0/1；195 个原有文件 hash 校验不变，没有新增模型调用。

## T4.2 首轮描述对比

`scripts/skill_trigger_eval.py` 复用真实系统提示、SkillManager 的索引渲染、SkillTool schema 和六个通用工具。每条请求使用独立消息，只采集首轮模型发出的调用，不执行任何工具、准备、修复或委派。输入包含全部五个 builtin Skill，候选只在内存索引替换 regression-fix、failure-triage 的 description；正文和生产描述不变。

人工候选保存在 `trigger_descriptions.json`。六条开发请求分别比较当前描述和候选，一共 12 次请求；自主集合正确率和错误数用于选择，显式请求作为不退化检查，同分保留当前描述。`selection.json` 在任何验证请求前落盘，随后只验证当前与开发胜出版本：当前胜出则再跑 5 次，候选胜出则再跑 10 次，总计最多 22 次。验证不重新选候选；没有收益时保留原描述。

```powershell
# 生成描述、清单、指纹与开发输入预览，不读取凭据
.venv/Scripts/python.exe scripts/skill_trigger_eval.py --output .mewcode/evals/trigger-preview

# 离线预设响应，只检查接线
.venv/Scripts/python.exe scripts/skill_trigger_eval.py --smoke

# 真实调用须先明确题量和费用口径；仅按批次覆盖模型
.venv/Scripts/python.exe scripts/skill_trigger_eval.py --real --model gpt-6-luna --max-response-tokens 768 --output .mewcode/evals/trigger-real

# 经确认后对已有轨迹补充阶段解释，不再调用模型
.venv/Scripts/python.exe scripts/skill_trigger_eval.py --supplement .mewcode/evals/trigger-real
```

`manifest.json` 冻结源码、Skill 资源、全部描述、开发／验证划分、模型配置及输入指纹；`request-preview.json` 只包含开发输入；各次 `requests.jsonl` 保存模型实际调用、回答、usage 和异常，`runs.json` 保存完成部分，`trigger-report.json/md` 保存统计与接受／拒绝理由。文本声称“已加载”不能代替实际 `skill` 激活请求；退出请求、未知 Skill、未知工具、非法参数不作为成功。截断、缺少 Done 和接口异常记未知；未知不与真实负例混为一谈。

首轮是观察边界，不强制模型必须先选 Skill，也不改变生产调用方式。连续三次接口异常停止，不自动重试；开发结果不完整时跳过验证。评测专用 OpenAI 适配发送输出上限并关闭独享连接，生产 Provider 和项目默认配置不变。CLI 的 `--real` 是显式真实调用入口，不会由本地 smoke 间接触发。

2026-11-06 的真实批次：

| 批次 | 请求数 | 结果与处理 |
| --- | --- | --- |
| `phase15-t4-2-real-20261106` | 17 | 原 gpt-6.1-terra 全部 HTTP 503，没有模型结果或 usage；独立留档，不计算选择准确率。此后补连续失败停止逻辑 |
| `phase15-t4-2-luna-probe-20261106` | 1 | 用户授权探测、改用 gpt-6-luna，返回 OK，供应商 usage 为 18474 token |
| `phase15-t4-2-luna-real-20261106` | 17 | 开发当前与候选原规则均 5/6，自主均 4/4，显式均 1/2；同分保留当前，当前验证原规则 4/5，正式批次 344666 token |

费用按用户后续确认暂记未知，不能据此声称满足早先的 3 元上限。token 使用供应商返回值；接口有额外计量内容的可能，不能把提示词本地估算冒充实际计费。以上各批分别留档，不合并模型、不丢弃失败、不重复跑出有利结果。

组合题要求先诊断再修复，首轮两版都只请求 failure-triage。原评分仍将未同时请求 regression-fix 计为漏触发，原记录不变。经用户确认另附 `stage-supplement.json/md`：以首轮必须诊断、允许修复解释相同轨迹，开发两版 6/6、当前验证 5/5。该口径为事后解释，不用于候选选择，不是未见独立验证收益，也不证明后续会完成修复。

结论是当前描述在本次有限请求上未被候选超越，保留当前版本；T4.3 的完整任务结果见上节和章节任务效果记录，T4.4 的经验迁移尚未评测。
