# 评测系统基座设计与实施顺序

> 当前状态：B1～B7 的本地评测闭环已接通，Opik 已自托管并完成无付费上传读回。使用方法、实测记录与边界见 [评测系统使用说明](../../evaluation.md)。自进化器和通用数据集适配尚未实现。

**目标：** 先建立可运行、可查看、可复核、可比较的 Coding Agent 评测基座，再让进化器直接消费它的反馈。

**架构：** 本地评测服务复用当前 Agent 执行与评分代码，SQLite 保存索引，文件保存原始产物；Opik 提供实验和轨迹能力，轻量控制台补齐项目自己的验收、复核和学习视图。

**技术选择：** Python 3.10+、现有 Pydantic、SQLite、FastAPI/Uvicorn、原生 HTML/CSS/JavaScript、Opik 自托管。Web 与 Opik SDK 使用可选依赖，不增加普通 CLI 用户的必装项。

**范围：** 单机、单项目、一次运行一个任务。先接现有修复与诊断评测，不更改 Agent 自主规划、Skill 正文和原评分规则；自进化暂时只预留输入输出契约。

## 1. 用户能使用的功能

| 功能 | 第一版行为 | 界面入口 |
| --- | --- | --- |
| 管理题库 | 登记现有题目、公开要求、初始文件、难度、来源族、数据划分和评分版本 | 任务集 |
| 导入历史 | 只读导入已有 plan/manifest、results、report、review 和逐题目录；保留原成绩与口径 | 实验 |
| 创建实验 | 选择题目、版本组、重复次数、模型与调用上限，先生成执行计划，再显式启动 | 实验 |
| 跟踪执行 | 查看排队、运行、评分和结束情况，以及已发请求、工具调用和阶段耗时 | 实验详情 |
| 查看单题 | 任务要求、最终答复、完整请求与响应、工具结果、证据、文件变化、评分依据和用量 | 运行详情 |
| 比较版本 | 按同题、同重复编号展示当前版与候选的目标行为、总验收和成本差异 | 对照 |
| 复核诊断 | 查看结论及其引用，记录复核人、理由与新评价修订，保留原始待审成绩 | 待复核 |
| 提供学习输入 | 返回机器可读的失败检查、相关轨迹引用和数据可用范围；支持成功案例 | 学习反馈 |
| 查看与导出 | 本前端内查看模型、工具和评分详情，下载原始 JSON/JSONL、Markdown 报告和汇总 CSV；另提供本地 Opik 页面链接 | 各详情页 |

“所有数据可查看”指本批次已采集且登记的材料均有入口。历史档缺少的时序、证据或版本明确显示“未记录”，不补造数据；原始大文件按需分页读取，不一次塞入页面。

## 2. 为什么保留 Opik，还需要轻量控制台

Opik 负责已有的实验和轨迹展示能力。我们的题目带有仓库夹具、修改范围、行为断言、交付条件，以及诊断待复核状态；这些项目语义由本地服务解释。

控制台作为统一入口，展示上述项目语义、登记的原始产物，以及通过 Opik API 读取的轨迹信息。用户日常在我们的前端即可查看完整运行详情，不需要前往 Opik 官网；自托管 Opik 自己的本地界面仅为可选的补充入口。第一版复用 Opik 数据接口，不复制其通用追踪分析器、提示词管理器或优化器。Opik 停止运行时，仍可查看本地历史、执行本地检查；同步失败仅影响同步状态，不改变任务成绩，也不重新执行 Agent。

```mermaid
flowchart TD
    UI[轻量评测控制台] --> API[本地 API / EvaluationService]
    CLI[现有脚本与后续进化器] --> API
    API --> DB[(SQLite 索引与计划)]
    API --> W[串行调度 / 独立执行进程]
    W --> R[复用 run_one 执行内核]
    R --> A[原 AgentLoop 与工具]
    R --> J[原评分器与公开验收约定]
    A --> F[会话 / 工具证据 / 文件产物]
    J --> S[版本化结构化反馈]
    F --> API
    S --> API
    API --> O[Opik 适配器]
    O --> P[Opik 数据集 / 实验 / 轨迹]
    P --> O
    O --> API
    API --> L[后续进化器的学习视图]
```

这里的本地 API 是新控制台和进化器共用的入口；原评测 CLI 保持兼容，调用同一个执行内核。原脚本不是通过 HTTP 再调自己，Opik 也不再次运行同一道题。

## 3. 当前代码如何复用

| 当前实现 | 已有能力 | 接入方式 |
| --- | --- | --- |
| `scripts/skill_eval_cases.py::SkillEvalCase` | 题目、初始文件、允许修改范围和内容指纹 | 移到公共 model 模块并保留旧导入；补充独立注册元数据，不重建第二种题目格式 |
| `scripts/skill_eval_cases.py::prepare_workspace` | 为每次求解准备独立任务副本 | 保留任务装配能力，由注册的题库适配器提供 |
| `scripts/eval_skills.py::run_one` | 原 AgentLoop、Skill 激活、工具、证据、评分和产物 | 提取通用执行内核；旧函数保留兼容包装 |
| `scripts/skill_eval_recording.py::RecordedProvider` | 所有实际请求计数、usage、完整响应与错误 | 复用记录逻辑，新增批次额度回调，不另写模型调用包装器 |
| `scripts/skill_eval_recording.py::_ResponseBuffer` | 合并 TextDelta/ThinkingDelta 并保留块顺序 | 新轨迹页按完整块展示；旧日志可生成派生合并视图，原档不变 |
| `scripts/skill_eval_assessment.py::score_diagnostic` | frozen/dimensions 两种口径和待复核 | 显式传入冻结策略；不在展示层重算结论 |
| `scripts/eval_skills.py::summarize/render_report` | 汇总与报告 | 保留旧报告输出，新增统一视图，不追溯替换历史规则 |
| `context/evidence.py`、`memory/session.py` | 工具原文和会话 | 运行记录保存原位置与证据定位，不复制一套 EvidenceStore |

现有单题执行器仅覆盖 shared Skill 的主 Agent 求解，不支持 fork 评测。本基座第一版沿用这个范围，不把“有运行详情”描述成已经覆盖所有子 Agent 场景。

## 4. 数据对象与归属

| 对象 | 关键字段 | 谁维护 |
| --- | --- | --- |
| SuiteRevision | suite_id、revision、case_refs、split、source_family、scorer_revision | 题库注册模块 |
| AgentVersion | version_id、代码与资源 hash、模型配置、工具 schema、系统提示、记忆快照 | 实验计划模块 |
| BatchDraft | 题目与版本选择、重复次数、请求额度及输出上限，尚未冻结 | 控制台或 CLI |
| BatchPlan | batch_id、题目与版本组合、repeats、逐任务及总请求上限、输出上限、顺序 | EvaluationService |
| EvaluationRequest | run_id、batch_id、suite_revision、case_id、repeat、agent_version、split、budget_id | 调度器 |
| RunRecord | 执行状态、终止原因、时间、用量、artifact_refs、Opik 关联及同步状态 | 执行器与服务 |
| Assessment | run_id、revision、scorer_version、solved、原 accepted、分项、理由及判定来源 | 评分器；人工复核增加修订 |
| ArtifactRef | artifact_id、run_id、类型、相对位置、大小、hash、是否存在 | 产物索引模块 |
| EvaluationFeedback | RunRecord、指定 Assessment、版本、用量与产物引用 | EvaluationService |
| RunDetail | EvaluationFeedback、时间线、模型/工具调用引用、来源与数据完整性 | EvaluationService |
| LearningFeedback | 运行与评价修订、学习范围、公开检查、相关观察及产物引用 | 学习视图模块 |
| ComparisonReport | 配对条件、不可比较原因、逐项差异、胜负与待判定数量 | EvaluationService |

### 4.1 版本冻结

每次启动前保存 manifest：题目及来源族、评分代码/策略、实际模型与参数、工具清单、系统提示、Skill 整包、初始文件和记忆快照。

当前工作区存在未提交变更，不能只记 Git commit。快照保留参与运行文件的内容及 hash；本次运行使用该快照。历史批次缺少某个版本时，该字段为未知，仅作历史浏览，不能因为同名就当作可复用基线。

第一版接入 `baseline / skill / candidate` 既有组别。内部可使用稳定的 AgentVersion ID；展示名称不参与结果配对。

### 4.2 状态分为两层

**执行状态：** planned → queued → running → scoring → completed；取消、程序中断或请求上限结束记录 interrupted，装配或评分器异常记录 error。原始 AgentDone reason 和 error 另存，不能仅凭 completed 判断成功。

**评价状态：** passed、failed、pending_review、unavailable。统一反馈中的 solved 分别为 true、false、null、null；null 必须携带原因。

- 实际检查明确发现目标未满足：failed。
- 诊断资料齐全但语义结论尚需人工判断：pending_review。
- 接口不可用或评分器崩溃，尚不能判断目标是否解决：unavailable。
- 调用上限用完但功能断言全过：功能分项可以通过，验证/交付按真实记录判断；如果总验收要求未满足，则仍为 failed，并列出 budget_exhausted 原因。

执行中不产生最终总验收。每个评分项另有 passed/failed/unknown/not_applicable；不适用的项不计失败。原始 outcome 与统一评价映射均保存版本。

### 4.3 主指标与辅助指标

主指标沿用总体方案第 10.4 节的“实际解决问题”：修复需要目标、必要兼容、范围、实际验证及可用交付；诊断需要事实支持、必要区分观察、约定一致与有边界的建议。

前端同时展示目标行为、保留行为、范围、实际验证、交付和诊断分项，解释总验收。不能因为交付不完整就掩盖功能已修好，也不能因为行为通过就把旧总验收改成通过。

主报告先列已解决、未解决、待复核、无法判定及样本总数。只有全部完成判定时才显示总体解决率；已判定样本通过比例若提供，必须标注分母与判定覆盖率。用量、耗时与费用置于次级信息，价格或 usage 不完整时显示未知及已观测值。

历史导入保留 accepted 原值、旧判定口径和 review 的来源。不直接为全部旧档生成新的 solved 结论；只有登记的映射策略能生成带新 assessment_revision 的归一化视图，不能覆盖历史结果。助手分项复核不等同于人工总验收。

## 5. 一次完整使用流程

1. 打开控制台导入现有八题批次，不运行模型，逐题查看原始成绩、分项、答复和证据。
2. 登记开发任务集，选择当前版与候选版、模型、重复次数和请求额度。系统先生成每个 run 的计划及最大新增调用数。
3. 用户显式启动，串行调度器依次创建任务副本；同题的两组按冻结顺序交替执行。页面轮询本地状态，不触发额外模型请求。
4. 单题结束后运行既有评分器，写入原始结果与结构化反馈。按完整响应块更新页面，保留工具调用和证据关联。
5. 实验详情即时显示每题进度。所有题处理后，对照页分别显示新增解决、反向退步、共同解决、共同未解决、待判定和不可比较。
6. 自由诊断进入待复核列表。复核提交产生新 Assessment，页面明确选择原始评价或最新修订查看；两组比较必须使用一致规则。
7. Opik 适配器上传一次执行的结果与可展示轨迹。失败显示待同步，可单独重试上传；不重发模型请求。
8. 进化器尚未实现时，可直接查看或下载 LearningFeedback JSON。接入进化器后它通过同一接口读取允许学习的反馈，再提交新的版本与评测请求。

“比较”不是再运行实验；“重新评分”也不再运行 Agent。新执行、离线重评分和人工复核是三个不同操作，均产生可追溯记录。

## 6. 前端页面设计

采用一个本地 Web 控制台，五个一级入口；运行详情属于实验，不增加一套导航。FastAPI 同时提供静态页面与 JSON API，第一版不引入独立前端构建链。运行时每 2 秒轮询当前批次状态，历史详情按需加载。

### 6.1 任务集

展示任务 ID、题型、难度、来源族、数据划分与版本。详情展示公开任务要求、初始文件树、允许修改范围、公开验收项及评分器版本。维护者可以查看已登记的独立检查；学习视图另按数据范围裁剪。

第一版通过现有题库加载器和配置注册，不先实现浏览器内完整题目编辑器。修正题目必须登记新修订，已有运行仍指向旧版本。

### 6.2 实验与运行详情

实验列表显示题数、版本组、实际调用与上限、执行进度、结果分布和费用状态。运行详情以“时间线＋选中步骤的详情”为主，保留概览与分类页签。默认展示步骤和结论，展开后可查看完整数据，信息量不以首页预览长度为上限。

| 详情页签 | 展示数据 |
| --- | --- |
| 概览与结论 | run/batch/case ID、任务公开要求、执行状态、起止时间、停止原因、总验收、分项、最终答复和待复核原因 |
| 执行时间线 | 按记录顺序展示准备、Skill 激活、模型请求、工具执行、压缩、评分和结束；步骤的调用 ID、关联关系、开始/结束时间、耗时与异常 |
| 模型请求 | 每次实际发出的模型名称、参数、system、reminder 所在消息、messages、工具 schema；完整返回文本、工具调用、结束原因、接口明确返回的推理摘要（若有）、usage 和错误 |
| 工具调用 | 工具名、execution/tool_use ID、真实参数、执行目录、起止时间、stdout/stderr 或结果正文、退出码、错误、结果裁剪情况、完整证据位置及关联文件 |
| Skill 与上下文 | 实际加载的 Skill 和资源 hash、准备脚本输入输出、已读取参考/脚本、现有追踪器记录的退出与切换；压缩前后消息边界、摘要与结构化快照引用，以及记录到的预算估算 |
| 文件与差异 | 初始/最终文件树、文本 diff、Agent 的改写步骤、允许/越界文件、相应工具和证据；历史缺快照时明确提示 |
| 验证与评分 | Agent 实际执行的验证和外部评分器分开显示；逐项期望、实际观察、命令、输出、退出码、target/preserved/scope 等类型、评分版本、评价来源和复核修订 |
| 证据与关联 | evidence_id、来源调用/Agent、版本有效性、原文分页、相关检查与结论；从失败检查跳到观察，再跳回实际工具调用 |
| 用量与版本 | 总计及逐次请求的输入/输出/缓存 token、已观测值与完整性、耗时、价格来源、币种、调用额度、实际发出数；模型/工具/代码/提示/记忆/Skill/题目/评分版本 |
| 原始产物 | manifest、result、requests、events、answer、report、review、准备脚本输出和已登记快照；提供转义后的原始 JSON 与原文件下载 |

完整记录遵循以下约定：

- 模型请求展示 RecordedProvider 实际发送的快照，不用事后拼接消息冒充真实请求。reminder 已包含在当次消息中时通过定位展示，不重复计算输入。
- 继续按完整 TextBlock 展示和保存响应，不把单字 TextDelta 刷进日志。思考字段只展示接口明确返回且允许记录的内容，不声称能展示模型内部未返回的推理。
- 首字耗时、绝对时间或压缩统计尚未采集时显示“未记录”；新运行补充必要观察点，历史记录不通过猜测补齐。token 估算与接口实际 usage 分别标明。
- 新运行记录 run_id/call_id/execution_id/evidence_id 与 Opik trace/span ID 的映射，实现跨页定位。第一版执行范围仍为 shared Skill 主 Agent，不因此宣称新增了子 Agent 评测能力。
- 正文、大 diff 和原始请求按需分页，初始预览带原长度、是否截断与全文入口。页面折叠不丢弃原文，也不触发新的模型调用。API 凭证等机密字段不进入可展示的参数快照。

原始产物按 ArtifactRef 查找，不把用户输入的任意磁盘路径当作下载地址。文本先展示转义后的内容，Markdown 不执行嵌入脚本。只保留这些必要边界，不建设账号、多租户与复杂权限系统。

### 6.3 逐题对照

每行是一道相同版本题目的同次重复：两组的功能、总验收、验证、交付、请求数和 token。点击可并列看两份最终答复与相关检查，进一步跳转运行详情。

两次运行只有题目、评分、模型、预算、工具、初始文件和记忆条件一致，且允许差异只在实验变量上时，才参加配对汇总。条件不齐列“仅供参考”。一对存在 null 不计胜负；重复次数分别报告，不能把同题重复算作独立问题。

### 6.4 待复核

先呈现任务公开约定、答复、检查和证据，默认隐藏组别与版本名称，降低先入为主的影响。复核人选择已解决/未解决/仍无法判断，填写依据和不满足项；记录身份与时间，不称其为自动评分。

第一版支持结构化人工复核，不默认增加 LLM 裁判。新的复核不得改写冻结评分器；若规则有误，登记新 scorer_revision 后离线重评，并保留原始评价。

### 6.5 学习反馈

显示允许学习、当前保留或材料不足状态。查看失败检查、期望/观察、相关请求与证据引用及归因来源；支持输出 JSON。自由推断标为假设，检查确认的故障层标为事实。

运行详情与学习反馈引用同一 run_id、assessment_revision 和原始观察。运行详情面向人，提供完整浏览；LearningFeedback 面向进化器，先给失败/成功检查、相关步骤及 trace/span/call/evidence/artifact 引用，必要时按范围读取更多正文。两者不各自生成一份不同的评分，前端展开过什么也不会决定进化器能看到什么。

控制台维护者能浏览保留题不意味着进化器也能学习。`learning_feedback` 对当前保留测试返回明确 withheld 状态；只有登记新的数据划分修订后才开放给后续周期。普通 artifact 接口供本地维护者使用，不当作进化器的默认工具。

## 7. 服务与接口

EvaluationService 是权威业务入口，前端、CLI 和未来进化器共享它。先实现同进程接口，HTTP 是薄包装。

```python
from mewcode.evaluation.model import BatchDraft
from mewcode.evaluation.service import EvaluationService

service = EvaluationService(data_root)
batch = service.plan(BatchDraft(case_ids=["repair-alias"]))
# plan 只冻结；用户确认范围后再显式启动。
service.start(batch["batch_id"])
# 查询结果、学习反馈和对照均不新增模型请求。
run = service.result(run_id)
feedback = service.learning_feedback(run_id)
comparison = service.compare(baseline_run, candidate_run)
```

公共边界见 `evaluation/backends.py::EvaluationBackend`。第一版采用同步查询和独立执行进程，使用 `plan → start → result`；不额外叠加一个自动启动的 submit。`BatchDraft`、`Assessment`、`LearningFeedback` 使用 Pydantic，其余运行、计划与对照数据以可导出的字典返回，尚未另建独立版本注册服务。

| HTTP 接口 | 用途 | 是否调用模型 |
| --- | --- | --- |
| `GET /api/suites` | 题库与冻结修订 | 否 |
| `POST /api/imports` | 导入已登记评测目录，按来源与 hash 去重 | 否 |
| `POST /api/batches/plan` | 冻结配置并列最大请求数 | 否 |
| `POST /api/batches/{batch_id}/start` | 显式启动该计划的排队运行 | 是，受冻结额度限制 |
| `POST /api/batches/{batch_id}/stop` | 停止调度，终止当前任务并保存已有产物 | 不新增请求 |
| `GET /api/batches`、`GET /api/batches/{batch_id}` | 进度、分项和运行列表 | 否 |
| `GET /api/runs/{run_id}` | RunDetail 概览，含选定评价修订、来源与完整性 | 否 |
| `GET /api/runs/{run_id}/timeline?after={cursor}&limit=50` | 分页完整响应与工具事件 | 否 |
| `GET /api/runs/{run_id}/calls/{call_id}` | 当次实际请求、完整响应引用、usage 与相关工具步骤 | 否 |
| `GET /api/runs/{run_id}/trace`、`GET /api/runs/{run_id}/spans?cursor=...&limit=50` | 根轨迹与分页 span，携带来源和下一页游标 | 否 |
| `GET /api/artifacts/{artifact_id}?offset=0&limit=65536` | 文本、差异、证据或原始文件 | 否 |
| `POST /api/comparisons` | 指定批次及两版本生成配对报告 | 否 |
| `POST /api/runs/{run_id}/assessments` | 保存人工复核修订及理由 | 否 |
| `GET /api/runs/{run_id}/learning-feedback` | 后续进化器的学习视图 | 否 |
| `POST /api/batches/{batch_id}/sync` | 重试 Opik 同步，返回同步状态 | 否 |

这些是平台接口，**不注册成主 Agent 的模型工具**。未来进化器直接调用受预算和学习范围约束的服务，避免把维护界面的全部能力直接开放给它。

## 8. 反馈样例

以下是协议示意，不是新增实验成绩。例子展示“行为已经修好，但没有完成交付”的可解释反馈：

```json
{
  "schema_version": "evaluation-feedback-v1",
  "run_id": "run-example-001",
  "assessment_revision": 1,
  "case_id": "repair-example",
  "source_family": "example-config-family",
  "split": "development",
  "scorer_version": "coding-task-v1",
  "execution": {"status": "interrupted", "reason": "budget_exhausted"},
  "solved": false,
  "assessment_status": "failed",
  "checks": [
    {"id": "target", "status": "passed", "source": "external_oracle"},
    {"id": "preserved", "status": "passed", "source": "external_oracle"},
    {"id": "scope", "status": "passed", "source": "file_comparison"},
    {"id": "verification", "status": "passed", "source": "tool_observation"},
    {"id": "delivery", "status": "failed", "reason": "no_final_answer"}
  ],
  "attribution": {"layer": "undetermined", "source": "not_reviewed"},
  "usage": {"calls": 15, "complete": true, "monetary_cost": null},
  "feedback": {
    "availability": "available",
    "failed_checks": ["delivery"],
    "observation": "行为检查和实际验证通过，请求额度用完后没有最终答复。",
    "artifact_refs": ["artifact-result", "artifact-requests", "artifact-events"]
  }
}
```

反馈不直接写“必须修改 Skill”。先确认问题属于求解策略、运行时、环境、题目还是评分器；不能将缺少最终答复自动归咎于某个 Skill。

## 9. 存储、执行与 Opik 接线

### 9.1 本地存储

```text
.mewcode/evaluation/
├─ index.sqlite                 # suite、version、batch、run、assessment、artifact、sync
└─ batches/<batch-id>/
   ├─ manifest.json             # 冻结计划及真实使用的版本
   ├─ results.json              # 可导出的结果快照，数据库为索引而非改写原档
   ├─ report.md                 # 基于指定评价修订生成
   └─ runs/<run-id>/
      ├─ workspace/             # 单题独立任务副本
      ├─ requests.jsonl         # 完整响应块、usage 和异常
      ├─ events.jsonl           # 既有运行事件，页面可生成合并展示视图
      ├─ answer.md
      ├─ result.json
      └─ artifacts.json         # 证据、差异、准备结果及检查输出的登记
```

证据和会话继续保存在任务副本中的既有路径；ArtifactRef 指向它们。导入旧 `.mewcode/evals/...` 目录时只登记真实位置及原始 hash，不搬动、删除或修改文件。

单题原始成绩保存在 result.json；评价与复核修订在 SQLite 中追加保存，导出的批次 JSON 包含全部修订。正常批次结束时生成 results.json 和 report.md；中断前已落盘的日志与证据仍可查看。历史导入只登记和散列原文件，原始成绩、派生展示和人工评价保持明确来源。

### 9.2 执行与预算

API 进程负责页面和调度，长任务放在独立 Python 子进程，避免现有同步命令与评分阻塞页面。第一版一个执行槽位，SQLite 事务认领任务；不引入 Redis、Celery 或分布式调度。

RecordedProvider 在**实际发出每个请求前**通过回调领取逐任务和全批次额度，摘要与重试也领取。点击启动、轮询和重复提交已有 run_id 不再次执行已开始的运行。停止后保留在途请求的已发计数和未知结果，不宣称取消能退回费用。

重启时把遗留 running/scoring 标为 interrupted；保存已有产物，未完成任务不自动重跑。第一版不提供断点续跑；继续求解或重跑需创建新计划，获得新的 run 与独立额度。没有单价时费用为未知，不将 token 上限等同于人民币保证。

### 9.3 Opik 映射

| 本地对象 | Opik 表达 |
| --- | --- |
| SuiteRevision | 带修订标识的数据集，item 记录公开任务与 case hash |
| BatchPlan 中的版本组 | 一个实验；同批两组实验共享 dataset revision |
| run_id | experiment item 与根 trace 的稳定关联元数据 |
| 单次模型与工具调用 | 相应 span；完整原文仍可按本地产物定位 |
| 已明确检查 | feedback score，附原因、来源和 scorer/assessment revision |
| 待复核或 unavailable | 状态与原因元数据，省略未定义的 solved 数值分，不提交 0 分替代 |

使用 Opik 的已有结果记录能力上传预计算结果，不通过 `evaluate()` 再跑一次 Agent。适配器保存 dataset/experiment/item/trace ID 与本地映射，只补同步缺失项；重试前查询关联，防止生成重复实验。

Opik 中分项均值只供分项查看，主控制台按本地三态和完整分母生成结论。人工复核始终先落本地修订再同步，不在两个地方独立修改同一个权威成绩。SDK 与服务端版本在接入时固定并记录。

### 9.4 从 Opik 读取并在本前端、进化器中使用

Opik 自托管的服务与界面运行在本地。SDK 配置指向本地 API，例如官方默认 `http://localhost:5173/api`，不要求把数据上传官网或由人手工导出。

官方 Python SDK 提供读取 trace 内容、查询 span 和读取 experiment items 的能力。适配器提供 get_trace(run_id)、list_spans(run_id, cursor)、get_experiment_items(batch_id, cursor)，内部按固定 SDK 版本对接 `get_trace_content`、span 查询与 experiment item 读取能力；这些是查询，不执行 Agent 或调用 LLM。

```mermaid
flowchart LR
    F[本地日志 / 证据 / 评分] --> S[统一评测服务]
    O[本地 Opik API] --> A[OpikAdapter 查询与字段归一化]
    A --> S
    S --> U[本前端的运行详情]
    S --> L[受学习范围约束的 LearningFeedback]
    L --> E[后续自进化系统]
```

字段来源按以下规则确定，避免两套数据相互覆盖：

- 原始请求、证据正文、文件差异和权威 Assessment 来自本地已登记产物；Opik 保存同一次执行的展示副本与关联。
- Opik 的 span 层级和关联元数据可按需读取；在本地数据已完整时不再拉取和复制相同正文。响应标注 local/opik、实际对象 ID、更新时间及是否截断。
- 外部反馈或人工标注如果只存在于 Opik，先作为带来源的补充材料展示；未登记为本地 Assessment 修订前，不自动变成总验收或进化器的确定事实。
- Opik 尚未同步或不可用时显示同步状态，并返回本地已有详情；未同步不能解释为没有执行，也不导致评分被改为失败。
- 浏览器与进化器均访问 EvaluationService。浏览器不直接绑定 Opik SDK，进化器不抓网页，也不依赖前端或 Opik 页面保持打开。

第一版只读展示 Opik 数据；评价仍通过本地统一接口写入后再同步。查询返回的日志或 token 数据不增加模型调用次数，只有实际求解或以后启用的语义评判才可能消耗模型预算。

## 10. 文件与模块边界

| 新增/修改位置 | 责任 |
| --- | --- |
| `src/mewcode/evaluation/model.py` | 第 4 节类型及反馈 schema；共用题目类型 |
| `src/mewcode/evaluation/cases.py` | 注册已有 v1/v2/iteration 加载器与评分适配器 |
| `src/mewcode/evaluation/runner.py` | 提取单题执行内核，保持原执行和评分语义 |
| `src/mewcode/evaluation/store.py` | SQLite 索引、修订登记、原子认领及额度领取 |
| `src/mewcode/evaluation/service.py` | 计划、调度、结果、复核、对照、RunDetail 数据装配与学习视图 |
| `src/mewcode/evaluation/worker.py` | 独立进程启动单题，记录真实终止原因 |
| `src/mewcode/evaluation/artifacts.py` | 已登记产物读取、完整块时间线及差异 |
| `src/mewcode/evaluation/importer.py` | 只读导入历史、字段缺失和原口径兼容 |
| `src/mewcode/evaluation/backends.py` | 复用本地评分执行契约，对外保留 EvaluationBackend |
| `src/mewcode/evaluation/opik_adapter.py` | Opik SDK/REST 的实验与轨迹同步、trace/span/item 查询和来源归一化，不再次执行 Agent |
| `src/mewcode/evaluation/web.py`、`web/` | 薄 HTTP 包装与原生页面 |
| `scripts/eval_skills.py`、`skill_task_eval.py` | 保留 CLI 参数和默认 frozen 行为，调用公共内核 |
| `scripts/skill_eval_recording.py` | 复用现有记录器，增加可选批次额度回调；旧调用兼容 |
| `pyproject.toml` | 增加可选 evaluation、opik 依赖及控制台入口 |

不把平台逻辑放进 AgentLoop、SkillManager 或已有 context 模块。Agent 原运行时不依赖 Web 或 Opik。后续 evolution 模块只依赖 EvaluationService 和反馈类型，不直接读数据库表或 Opik SDK。

## 11. 分步实施与验收

每项均按“针对契约写检查 → 确认旧行为 → 最小实现 → 相关回归”执行。首先完成可浏览的本地闭环，再接入 Opik，再开展自进化。

### B1：公共类型、存储与历史导入

**交付：** 把现有八题十六次运行只读登记到 SQLite，可查询题目、原始成绩、评价来源、用量和产物。

**接口：** importer.import_batch(path)、store.get_run(run_id)、store.list_batches()；第 4 节类型及稳定 ID。

**验收：** 同一批导入两次仍为十六个 run；原 accepted 的 true/false/null 不变；助手 review 不升级总成绩；导入前后原批次内容 hash 不变；缺少 plan/usage/产物时返回明确未知。检查放在 `tests/test_evaluation_import.py`。

### B2：执行内核与冻结计划

**交付：** 新服务和旧 CLI 复用同一单题实现，能用固定 Provider 完成两组求解并产出原结构。

**接口：** service.plan/start/result；runner.execute_case、原 run_one 兼容包装；题库适配器显式传 diagnostic_policy。

**验收：** 同一输入的旧/新入口得到相同评分；shared Skill 行为、证据工具与完整响应保留；默认 frozen 和显式 dimensions 均有回归；工作区与资源快照隔离。检查放在 `tests/test_evaluation_runner.py`，重跑现有 `test_eval_skills.py`、`test_skill_task_eval.py`、`test_skill_eval_policy.py`。

### B3：后台运行与批次额度

**交付：** 单进程 Web 服务可以调度独立执行进程；模型请求、摘要和重试共用逐任务与全批额度，界面查询不受执行阻塞。

**接口：** service.start/stop、worker.run、store.acquire_request；RecordedProvider 可选预算回调。

**验收：** 两题各十五次但批次上限二十次时最多发二十次；摘要也计入；重复点击不重跑；停止与进程退出保留记录；重启不自动重发；固定 Provider 验证页面查询可响应。检查放在 `tests/test_evaluation_jobs.py`，补现有 `test_skill_eval_recording.py`。

### B4：三态评价、配对、复核与学习视图

**交付：** 分项与总验收可解释；相同条件才能配对；自由诊断可复核；反馈具备后续学习所需的检查和来源。

**接口：** service.compare、service.assess、service.learning_feedback；新增 Assessment revision。

**验收：** 行为通过但无最终答复不丢失分项；pending/unavailable 不计胜负；复核追加且保留原档；评分版本不齐不配对；保留题 withheld；失败输出仅开放当前允许学习的部分。检查放在 `tests/test_evaluation_import.py`、`tests/test_evaluation_jobs.py`。

### B5：轻量前端与所有产物入口

**交付：** 第 6 节五个入口以及运行详情；导入后无需模型调用即可浏览真实历史。

**接口：** 第 7 节 HTTP API；所有页面使用相同 RunRecord/Assessment，不另做一套评分解释。

**验收：** 历史列表→单题→实际模型请求→工具结果/证据→文件变化→逐项评分→对照可完整走通；模型请求可定位关联工具与证据，评分保留其检查名和产物来源；完整响应不拆单字；预览标注截断且全文可读；筛选与分页不改统计分母；unknown 不显示 0；长输出与窄屏可浏览；原始日志下载内容不被展示层重写。HTTP 检查放在 `tests/test_evaluation_web.py`，浏览器核对关键路径。

### B6：Opik 自托管与同步

**交付：** 固定兼容版本的本地 Opik，一组真实已存在的实验记录可查看数据集、轨迹和分项；本前端可通过统一服务直接展示 trace/span 内容，另有本地 Opik 界面链接。

**接口：** OpikAdapter.sync(batch_id)、sync_status、get_trace、list_spans、get_experiment_items；记录所有外部对象 ID。适配器不实现 execute，避免和实际求解后端混淆。

**验收：** 先本地固定 Provider 产生记录后上传，再通过 Opik API 读回 trace/span 与实验项，核对本前端和学习视图引用同一运行；无需打开 Opik 界面；分页能读全而不把截断当完整；断连不改成绩，再同步不新增求解请求、不重复已有实验；null 不作为 0 分；本地与 Opik 的 run_id、版本和已知检查值一致。SDK 契约用适配器替身检查，真实自托管用一次无付费同步和查询检查。

### B7：完整基座验收

**交付：** 一次本地端到端演示：历史导入→题库计划→固定 Provider 两组运行→检查→待审复核→对照→学习反馈→Opik 展示。

**验收：** 新开服务后历史仍可查询；原批次未修改；所有新增请求预算为零时不能调用远程 Provider；输出明确区分固定响应演示和真实模型结果。真实求解验收另行配置预算，不因本地演示通过自动触发。

基座完成标准：人能完整追溯一次结果，程序能取得同一份可信反馈，候选能按相同条件重新评测。到此再实施经验提炼、Skill 候选生成和自动采用。

## 12. 参考与关联

- [自进化整体方案](2026-11-09-self-evolving-coding-agent.md)：本设计将其中统一评测系统先行落地；E6 由 B1～B7 细化，不重复建设另一套服务。
- [当前评测执行器](../../../scripts/eval_skills.py)、[记录器](../../../scripts/skill_eval_recording.py)、[诊断评价](../../../scripts/skill_eval_assessment.py)：当前复用依据。
- [Opik 预计算结果接入](https://www.comet.com/docs/opik/evaluation/advanced/log_experiments_with_rest_api)：记录已存在的结果与轨迹，不重复求解。
- [Opik 自托管](https://www.comet.com/docs/opik/self-host/overview)：本地开发部署选择。
- [Opik span 查询 SDK](https://github.com/comet-ml/opik/blob/main/apps/opik-documentation/python-sdk-docs/source/rest_api/clients/spans.rst)、[实验项读取 SDK](https://github.com/comet-ml/opik/blob/main/apps/opik-documentation/python-sdk-docs/source/Objects/Experiment.rst)：自有前端与学习视图通过 API 读取的能力依据，实施时锁定对应版本。
- [FastAPI 静态文件](https://fastapi.tiangolo.com/tutorial/static-files/)、[生命周期](https://fastapi.tiangolo.com/advanced/events/)：轻量控制台与调度生命周期。
