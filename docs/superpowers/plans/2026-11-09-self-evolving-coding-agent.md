# MewCode 自进化 Coding Agent 工程方案与实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: 使用 `executing-plans` 按任务顺序实施，每项完成后检查其独立验收条件。本文件是待审阅的工程设计，不代表功能已实现或已授权付费评测。

**Goal:** 让 Agent 从真实编程任务的执行反馈中积累有来源的项目经验，并自动提出、验证和采用有效的 Skill 改进，使后续同类未见任务更容易被解决。

**Architecture:** 保留现有 Agent 的自主规划与工具执行，以统一评测系统产生的结构化反馈驱动学习闭环：自动运行、自动评测、反馈提炼、候选复评、版本采用。日常会话的运行片段作为补充来源，项目经验和核心 Skill 分别采用不同的验证强度。

**Tech Stack:** Python >=3.10、现有 Provider/AgentLoop/Skill/证据/会话接口、Pydantic 2、Markdown/YAML、标准库 sqlite3、pytest。第一版自行实现小规模候选优化，不要求接入额外训练平台。

**状态与日期：** 设计稿，2026-11-09；已按“自主评测直接驱动进化”整合架构。本次只修改本文档，不修改运行时代码、不发送评测模型请求。

## 1. 要解决的问题与能力范围

当前 Agent 可以保存会话、压缩上下文、自动写记忆、加载 Skill，并记录 Skill 的版本与资源使用。但这些能力尚未形成“从执行中发现有效方法，验证后改善后续任务”的自动闭环。

本方案围绕三个可观察的问题设计：

| 问题 | 自进化行为 | 最终要观察的改善 |
| --- | --- | --- |
| 换一个任务后，又重新探索同一仓库的入口、生成流程或兼容约定 | 从有来源的观察中积累项目经验，后续按需读取 | 后续任务正确使用项目约定，减少因缺少知识造成的返工 |
| 多个任务重复出现相同的处理缺口 | 汇总独立案例，提出适用条件清楚的 Skill 修改 | 未见任务的问题解决率、验证与交付完整度改善 |
| 改过 Skill，却无法确定是有效经验还是对旧题的适配 | 固定候选与评测条件，比较当前版和新候选 | 对新任务有效，且没有扩大修改范围或损害保留行为 |

第一版的进化对象是两个现有 Skill 的正文和参考：`regression-fix`、`failure-triage`。先让项目范围内的知识与方法变好，再考虑跨项目推广。脚本和工具实现的自动修改放在后续版本；模型权重训练属于另一条研发路线。

实施优先级调整为：先完成独立可用的评测基座，再接经验提炼、Skill 候选与采用闭环。基座先覆盖已登记任务，用明确的任务 ID、检查项和运行边界减少不确定性；日常开放会话作为补充数据入口，相关事项识别和联合记忆提取可以随后接入。

成功标准是解决更多真实问题。记录条数、Skill 字数、反思次数、资源读取次数只解释过程，不作为最终收益。

## 2. 现有能力与复用边界

以下事实已按当前工作区源码核对，历史测试数量和旧批次结论不作为本设计的实现证明。

| 已有组件 | 当前职责 | 本方案如何使用 |
| --- | --- | --- |
| `agent/loop.py`、`agent/events.py` | 执行工具并发出 `AgentDone` 等事件 | 记录一次运行的客观边界，不把 completed 当成问题已解决 |
| `memory/session.py`、`conversation.py` | JSONL、稳定 message_id、恢复与压缩批次 | 保存学习边界，按 ID 定位原始消息，避免重复保存整段对话 |
| `context/evidence.py`、`tools/context.py` | 工具原文、版本、证据读取与 ID 解析 | 提供经验的事实依据，继续使用原存储与 `read_evidence` |
| `context/state.py`、`context/runtime.py` | 运行状态及压缩边界内的语义工作状态 | 辅助理解历史，不能替代当前任务结束判断 |
| `skills/tracking.py`、`skills/version.py` | 激活、参考、脚本及资源 hash | 关联任务与实际 Skill 版本，判断资源是否被使用 |
| `skills/loader.py`、`skills/manager.py` | project/user/builtin 优先级、激活、shared/fork、单项退出 | 增加可选的已采用版本解析；继续使用原激活入口 |
| `sysprompt/reminders.py::SkillReminder` | 将已激活 SOP 放进现有 reminder | 继续承载 SOP 与简短参考入口，参考全文仍按需读取 |
| `memory/notes.py::NoteStore` | 每 5 个完成回合或记忆关键词触发一次 LLM 更新 | 与经验提炼协调，避免重复提取同一类内容 |
| `scripts/eval_skills.py::run_one` | 实际 Agent、工具、权限、证据与外部评分 | 接入冻结的 Skill 版本作为评测变量 |
| `skill_eval_recording.py`、`skill_eval_assessment.py` | 调用记录、usage、诊断分项与待审状态 | 继续保存收齐的响应；保留 `accepted=null`，不冒充成功或失败 |

需要新增的是学习数据与版本选择，不新增通用 TaskCoordinator，也不复制 TaskContract、WorkingState、EvidenceStore 或后台子 Agent 的任务状态。

### 与记忆、上下文压缩的关系

- **会话与压缩：** 负责当前会话在上下文受限时仍保留历史要求和进度。压缩仍按原设计触发，不承担自进化的调度职责。
- **自动记忆：** 负责用户偏好、反馈、稳定项目事实和外部资料。
- **Skill 经验：** 负责有适用条件的排查、修复与验证方法，以及这些方法使用的项目知识。

两类知识在语义上可能相邻。开启自进化时，同一来源的操作方法归入 Lesson，自动记忆可以保存指向它的引用，避免复制正文。用户明确要求记住的偏好仍交给原记忆模块。

## 3. 总体架构与模块归属

```mermaid
flowchart TD
    A[数据集与固定验收规则] --> E[统一评测系统]
    E --> B[Coding Agent 与指定版本]
    B --> T[会话 证据 补丁 用量]
    T --> E
    E --> F[可学习的结构化反馈]
    F --> L[进化器提炼经验与生成候选]
    L --> C[不可变候选版本]
    C --> E
    E --> P[采用策略]
    P --> R[项目当前版本]
    R --> B
    U[日常用户任务] --> B
    T --> W[运行片段与记忆协调]
    W --> L
    E --> V[可接入的评测平台与结果界面]
```

主 Agent 继续决定如何处理用户任务。评测系统负责任务装配和结果判断，进化器直接使用被允许学习的评分项及执行数据；采用策略负责是否让候选成为后续默认版本。正常运行不需要先经过分类模型，也不为每个工具结果增加一次反思调用。

### 3.1 三个执行角色与一个版本控制点

| 角色 | 输入 | 输出 | 自主范围 |
| --- | --- | --- | --- |
| Coding Agent | 任务、仓库副本、固定 Skill/记忆快照、工具预算 | 修改、答复、工具轨迹与验证观察 | 自主规划、选择工具和处理问题 |
| Evaluation System | 固定任务约定、Agent 产物、冻结评分器 | 分项结果、solved 三态、成本、失败信息及来源 | 自动执行已登记检查；语义判断不足时保留待审 |
| Evolution Agent | 可学习反馈、相关轨迹、当前 Skill、已有经验 | LessonDelta 与修改候选 | 分析处理缺口、提炼可复用方法、提出有限候选 |
| Release Policy | 当前版与候选的配对报告、反例、预算 | 采用、拒绝、待审或回退 | 按预设规则自动决策 |

Evaluation System 不必全部由 LLM 实现。可执行检查、版本比较和预算由代码处理；根因解释等自由文本可以使用辅助模型意见，但这种意见不替代可靠的判定标准。进化器只能改允许的经验和 Skill 资源，不修改本轮评分器及保留题。

### 3.2 评测系统的五项能力

1. **任务与数据集注册：** 保存任务 ID、来源族、仓库版本、公开约定、难度、数据划分和检查规则版本。
2. **统一运行：** 给当前版或候选准备相同初始条件，调用原 AgentLoop，保存实际文件与完整轨迹。
3. **多维判定：** 分开判断目标行为、保留行为、范围、实际验证、交付和诊断依据，不只返回一个总分。
4. **实验与产物存储：** 管理 run_id、模型/Skill/工具/记忆版本、用量和 artifact 地址，支持逐项追溯。
5. **反馈与比较 API：** 向学习器提供可学习视图，向采用策略提供完整比较结果，两种权限与用途分开。

评测注册任务中，一次 run 的结束和检查结果是明确事件，不需要先通过会话语义判断任务是否结束。日常任意聊天只有在形成可复现任务和明确约定后，才能进入全自动效果评测；其他会话继续按第 4 节整理材料。

### 3.3 如何接入已有评测平台

**本项目采用本地自托管 Opik，评测基座已接通；经验提炼与自动采用尚未实现。** 选择依据是其 Python SDK、数据集和实验管理、自定义指标、完整任务轨迹，以及后续可选的 Agent Optimizer 能力。官方提供 Windows 与 Docker 配合的本地部署方式，适用于当前开发环境；本地安装定位为开发使用。

| 项目需求 | Opik 的接入职责 | 保留在项目内的职责 |
| --- | --- | --- |
| 任务集与版本 | 记录任务元信息、来源族、数据集修订和实验关联 | 实际仓库夹具、独立验收资产与学习可见性策略 |
| 实验与轨迹 | 展示 Agent/模型/工具执行、输入输出和版本标签 | 原始 JSONL、证据存储、工具权限和任务副本 |
| 自定义评分 | 接收目标、兼容、范围、验证、交付等分项与原因 | 执行代码检查并决定每个分项的事实结果 |
| 评测驱动进化 | 通过 EvaluationService 提供实验结果与相关轨迹 | 经验提炼、多文件 Skill 候选、采用门槛与回退 |

第一版为 Opik 增加平台适配器，任务函数调用现有执行内核一次，自定义指标读取该次检查结果，避免为了接入平台重复执行一遍 Agent。`solved=null` 用待审状态记录，不写为 0 分；平台只对已判定样本计算的均值不能当作全体任务成功率。

Opik Agent Optimizer 可作为后续提示词候选优化的适配方向，但不直接等同于对完整 SKILL.md、references、脚本资源包的自动进化。当前版本构建、数据隔离和采用决策继续按本方案实现。

评测先行的功能、前端、数据归属和 B1～B7 实施顺序见[评测基座设计](2026-11-09-evaluation-foundation.md)。控制台提供任务、完整运行详情、原始产物、分项与待复核的统一入口，通过 API 直接读取本地 Opik 的轨迹，不要求访问官网。前端与进化器复用同一评测服务、评价修订和来源；不为进化器另建一套成绩。

MLflow GenAI 与 Langfuse 也支持自定义评测和实验，本项目按 Agent 评测与反馈闭环的需求优先选择 Opik，不同时部署多套平台。接入不要求更换现有 AgentLoop 或模型 Provider。

在评测执行内核外增加 EvaluationBackend 接口。第一版由本地实现复用现有运行器与评分器，外部平台可通过适配器提供数据集、实验记录、标注和结果查询；如果平台仅提供轨迹展示，实际任务执行与检查仍由本地内核承担。

EvaluationService 是进化器访问成绩的唯一入口。一个评测 run 指定一个权威结果源，外部展示副本不独立改变结果；人工复核通过新的 assessment_revision 保存，历史原始成绩继续保留。EvolutionStore 只保存 run_id、反馈引用及候选关联，不另外维护一套可独立修改的成绩。

第一版同进程通过函数调用和持久化 job 串起闭环。将来拆成服务时，保留相同的 submit/result/learning_feedback/compare 契约即可，不先建设消息总线或微服务集群。

| 新增路径 | 职责 |
| --- | --- |
| `src/mewcode/evaluation/model.py` | 任务和评测反馈契约；将现有 SkillEvalCase 移入公共模块并保留旧导入兼容 |
| `src/mewcode/evaluation/runner.py` | 从现有 run_one 提取通用执行内核，原脚本调用同一实现，不复制第二套循环 |
| `src/mewcode/evaluation/service.py` | submit/result/learning_feedback/compare、数据视图和结果事件 |
| `src/mewcode/evaluation/backends.py` | 本地评分与 Opik 平台适配；题库特定加载与评分通过依赖注入，SDK 为可选依赖 |
| `src/mewcode/evolution/model.py` | RunSlice、SourceRef、Episode、Lesson、Candidate 等学习领域类型 |
| `src/mewcode/evolution/store.py` | SQLite 元数据、去重、队列、调用额度、发布指针；原文继续在既有 JSONL/证据中 |
| `src/mewcode/evolution/collector.py` | 订阅运行事件，产生客观片段、关联父子运行与 Skill 版本 |
| `src/mewcode/evolution/policy.py` | 是否入队、如何分批、何时提出核心修改、是否满足采用条件 |
| `src/mewcode/evolution/reflection.py` | 构造受限输入，一次调用输出经验及事项关联候选 |
| `src/mewcode/evolution/curation.py` | 来源核验、结构化事实检查、增量整理、候选资源包生成 |
| `src/mewcode/evolution/releases.py` | 不可变资源版本、已采用版本解析、撤回与回退 |
| `src/mewcode/memory/maintenance.py` | 合并记忆与经验提取的调度适配，不承载 Skill 的业务规则 |
| `scripts/eval_evolution.py` | 学习阶段与冻结评测阶段的装配、预算和报告 |
| `tests/fixtures/evolution/` | 本地轨迹、反例与开发案例，和最终保留题分开 |

第一版只在本地进程内串行处理学习任务；待处理工作写入数据库，重启后恢复状态但不自动重发结果未知的模型请求。没有常驻轮询服务或外部消息队列。

repo_id 由实际 Git 工作树根目录的规范路径计算；非 Git 项目使用工作目录。默认只在同一工作树的会话间积累经验，子 Agent 的来源归属由父运行显式传递；新建 worktree 或移动项目不自动获得另一个范围的经验。跨工作树共享和项目迁移可以显式导入来源，但不作为第一版前置条件。

## 4. 运行边界、事项结束与共性问题

### 4.1 可可靠观察的是一次运行结束

`AgentDone("completed")` 的现有触发条件是模型响应没有继续调用工具。它可能是在交付结果，也可能是在追问用户。

因此，运行时只创建 **RunSlice：一次 AgentLoop.run 的过程片段**。RunSlice 保存结束原因，不自行宣告用户目标已经完成。取消、报错和预算耗尽同样可以留下片段。

主对话中的现有 task_id 主要关联会话；新增加的 episode_id 仅用于组织学习材料，不改变原任务 ID 和状态机。

### 4.2 跨轮事项如何关联

批量反思时，模型在同一次调用中提出关联建议：当前片段属于已有事项，还是以某条实际用户消息为新事项起点。程序验证它引用的消息与片段存在，再生成稳定的 episode_id。

| 场景 | 学习材料如何组织 |
| --- | --- |
| “修复导出问题”后又说“还有一个边界没处理” | 原事项的延续，结果可以从 resolved 修订为 unresolved |
| 修复前询问参数，用户随后补充参数 | 同一事项仍 open；追问回合不是成功样本 |
| 用户提出另一项独立功能 | 新事项，旧事项是否解决仍根据证据记录 |
| 主 Agent 委派子 Agent | 子运行引用父运行；父子观察可以补充来源，独立案例计数仍归同一事项 |
| /resume 后继续处理原问题 | 沿 JSONL 的稳定消息 ID 和已有事项索引关联 |
| /clear、Skill 退出或进程中断 | 只记录运行或激活边界，不能推导业务成功 |

事项的 `open/closed/uncertain` 表示材料组织状态；结果的 `resolved/unresolved/unknown` 单独记录。模型的 resolved 是待核实判断，不直接产生“已验证”标签。歧义事项保持 uncertain，不参与三案例共性门槛。

历史无运行标记的 JSONL 可以离线导入为边界不完整的材料，但不能凭缺失信息制造独立成功案例。

来源 ID 能防止技术重复，但程序无法仅靠 ID 证明两个请求在语义上独立。自动关联只是候选判断；正式评测使用预先标注的来源族核对，日常记录中不明确的独立性保持待确认。

### 4.3 什么叫“已经解决”

有明确外部验收的评测，以冻结的外部判定为准。日常任务只有得到具体用户确认或可核实的目标观察，才记录相应范围内的解决依据；“好的”“继续”和模型自述完成不足以单独确认。

测试通过可以支持被测试行为；诊断的成对探测可以支持某个机制；文件与配置观察可以支持项目事实。每条依据都要注明覆盖范围。工具退出码、引用可读取与结论正确分别保存。

未解决事项仍可产生负面经验或已确认事实，例如一种猜测被实际探测排除。预期失败的复现命令也是有价值证据，不能因为退出码非零就丢弃。

### 4.4 什么叫“共性”

日常开放会话中，对核心 Skill 修改的初始触发条件为：同一 Skill、相容的适用条件、相同的处理缺口，且来源覆盖至少 3 个可区分的事项。

已登记的开发评测提供明确检查与重放条件时，一次有效失败就可以触发局部候选，不强制等待三个失败。该条件只是缩短候选生成的等待，采用仍要通过独立验证，单题修好不能证明泛化。

模型提出分组及理由，程序对来源去重并计算数量。相同评测题及其改名变体、同一事项的恢复与重试、父子 Agent 的重复报告只算一个来源族。来源关系不清楚时保守地不增加独立计数。

分组键包含 `skill + scope + applicability + failure_mechanism + proposed_action`。第一版用小型条目索引供模型匹配已有组，不建设向量检索服务。分组不确定时保留候选，达到三条并不自动证明经验可泛化。

“连续三次命令失败”不构成共性；“三个独立任务都在没有核实原始入口条件时进行了归因，之后都被实际入口观察推翻”才可能构成同一种方法缺口。

单次明确项目事实可走项目经验通道，不必等到失败三次。三案例门槛是控制核心改动频率的工程参数，不是统计显著性标准。

## 5. 类型与内部接口

### 5.1 数据类型与唯一归属

新类型均以 Pydantic 冻结模型定义，禁止未知字段。以下是必须保存的字段，ID、时间、实际资源 hash 和来源身份由程序绑定。

| 类型 | 主要字段 | 边界 |
| --- | --- | --- |
| `EvidenceLocator` | task_id、agent_id、evidence_id | 只定位既有 EvidenceStore，不复制 EvidenceRef 或正文 |
| `SourceRef` | session_path、run_id、message_ids、evidence_locators | 定位原材料；跨任务的同名 msg-0 不视作同一来源 |
| `SkillVersionRef` | name、base_hash、release_hash、activation_id | 区分用户选择的原 Skill、实际资源版本与单次激活 |
| `RunSlice` | id、repo_id、session_id、root_run_id、parent_run_id、user_message_id、source、skills、stop_reason、started_at、ended_at、evaluation_run_id | 客观执行边界；stop_reason 复用已有 StopReason；日常运行 evaluation_run_id 可为空 |
| `Episode` | id、anchor_source、run_ids、source_family、boundary_status、outcome、outcome_sources | 学习事项索引，不替代原 TaskInfo/WorkingState |
| `Lesson` | id、skill、kind、scope、applicability、observation、fact_payload、recommended_action、exceptions、sources、dependencies、status | kind 为 fact/strategy；status 为 proposed/checked/active/suspended/rejected |
| `LessonDelta` | operation、target_id、proposal | operation 为 add/update/deprecate；更新已有条目时必须给 target_id |
| `Candidate` | id、kind、skill、base_hash、parent_release、lesson_ids、changed_paths、artifact_hash、evaluation_manifest、status | kind 为 reference/body；status 为 proposed/checking/eligible/rejected/pending_review/adopted |
| `ReflectionInput` | run_ids、evaluation_feedback_refs、sources、existing_episode_index、existing_lesson_index、memory_request | 有限输入；只允许学习的数据视图可进入 evaluation_feedback_refs |
| `ReflectionResult` | episode_updates、lesson_deltas、memory_ops、usage、request_id | 语义建议和原记忆操作；不是发布命令 |

评测侧另外定义三个轻量契约：EvaluationRequest 指定 suite_revision、case_id、repeat、agent_version、split、budget_id，一次 submit 对应单题的一次运行；EvaluationFeedback 指向原始结果并保存分项、solved、轨迹及来源；LearningFeedback 是按数据划分生成的只读学习视图。批量任务由控制器多次 submit。CheckResult 复用或适配原评分分项，不能让演化模块再创建一份不同口径的判定。

评测运行的 Episode 直接使用 case_id/revision 与 source_family 绑定边界和去重键，结果引用评测判定；这条链路不再调用模型推断任务身份。开放会话才需要语义关联建议。

Lesson 的 dependencies 复用既有 FileVersion 与 RepoSnapshot 中必要的文件版本信息。经验发生时的版本与当前适用性分开；历史观察不因后来代码变化被改写。

`evaluation_manifest` 指向冻结计划，评测成绩引用既有 result.json/report，不另建一份通用 TaskResult。模型输出先解析成不带可信身份的 proposal，再由程序形成上述持久化对象。

### 5.2 接口契约

下列均为计划新增的内部接口；`/evolve` 是本地用户命令，不注册为模型工具。

```python
# collector.py：订阅现有事件，结束时写出 RunSlice。
class EvolutionCollector:
    def begin(self, session, user_message, *, parent_run_id=None) -> str: ...
    def observe(self, event) -> None: ...
    def finish(self, reason) -> RunSlice: ...

# store.py：数据库只持有索引、元数据和发布状态。
class EvolutionStore:
    def add_run(self, run: RunSlice) -> bool: ...
    def pending_runs(self, limit: int) -> tuple[RunSlice, ...]: ...
    def record_reflection(self, result: ReflectionResult) -> None: ...
    def active_release(self, skill: str, base_hash: str) -> str | None: ...

# reflection.py：每个批次最多一次提炼调用。
async def reflect(batch: ReflectionInput, provider, budget) -> ReflectionResult: ...

# curation.py：来源检查不等于自动证明语义正确。
def validate_lesson(lesson: Lesson, evidence_resolver) -> tuple[str, ...]: ...
def independent_support(episodes: tuple[Episode, ...]) -> int: ...
def build_candidate(candidate: Candidate, base_root, output_root) -> str: ...

# releases.py：返回完整、不可变的 Skill 资源根目录。
def resolve_release(stub, store: EvolutionStore): ...
async def refresh_adopted(manager, ctx, store: EvolutionStore) -> tuple[str, ...]: ...
def adopt(candidate_id: str, report_path, store: EvolutionStore) -> str: ...
def rollback(skill: str, release_id: str, store: EvolutionStore) -> None: ...

# scripts/eval_evolution.py：装配并复用 run_one。
async def evaluate_candidate(candidate_id: str, manifest_path) -> str: ...

# evaluation/service.py：进化器始终从这一入口取评测反馈。
class EvaluationService:
    async def submit(self, request: EvaluationRequest) -> str: ...
    async def result(self, run_id: str) -> EvaluationFeedback: ...
    def learning_feedback(self, run_id: str) -> LearningFeedback | None: ...
    def compare(self, baseline_run: str, candidate_run: str): ...

# evaluation/backends.py：本地与外部实现都返回同一个反馈契约。
class EvaluationBackend:
    async def execute(self, request: EvaluationRequest) -> EvaluationFeedback: ...

# policy.py：采用判定是确定性函数，调用参数全部来自冻结报告。
def adoption_allowed(
    *, additional_solved: int, independent_wins: int, regressions: int,
    pending: int, scope_regressions: int, validation_regressions: int,
    within_budget: bool,
) -> bool: ...
```

接口中 session、user_message、event、provider 和 stub 分别使用现有 SessionStore、Message、AgentEvent、Provider 和 SkillStub。路径统一在实现时标注 Path；返回 str 的构建/采用接口返回内容 hash 或版本 ID，评测接口返回报告绝对路径。

对主 Agent 保留 `skill`、`read_file`、`run_command`、`read_evidence` 等原工具。经验提炼调用的 tools 为空，只能提交 JSON 候选；核心修改候选同样只能输出文件增量，由本地代码构建资源包。

## 6. 触发、反思与记忆协调

### 6.1 触发与调用预算

初版策略采用确定性筛选，再让一次反思调用决定是否有可保留的经验：

1. 一次运行结束，记录片段；纯问答且没有任务工具观察时不进入自动经验队列。
2. 有 Skill 激活或使用记录，且有新的工具观察或具体纠正，才成为可处理片段。
3. 默认累计 3 个尚未处理的合格片段后提炼，或由用户运行 `/evolve run` 提前处理。
4. 每批最多 3 个片段、最多 3 条 LessonDelta。模型可以返回空数组，空结果同样计费与留档。
5. 同一片段只成功提炼一次；关联事项后可继续接收新片段，不重复提取旧范围。

在评测驱动模式下，完成事件携带 run_id 和 assessment_revision。开发反馈通过 learning_feedback 直接入队，可跳过三片段等待；同一评测及相同判定修订只处理一次，新人工复核作为原评测的更新，不增加独立案例数量。学习器可以批量分析多个失败，触发事件本身不必调用 LLM。

当同一时刻原自动记忆也满足更新条件且学习额度可用时，合并成一次调用；若只有记忆触发，则仍只处理记忆。开启自进化后只保留一个后台维护调度入口，避免现有 `NoteStore.update` 与新反思请求并发处理同一回合。

默认每个项目每天最多 2 次学习请求，反思和核心候选生成共用此额度。反思单次输入估算上限 12000 token、输出上限 2048 token；超过输入上限时先减少片段数量，不能静默裁掉关键失败或后续纠正。上下文估算复用 TokenEstimator；次数、实际 usage 与货币预算由小型本地额度记录管理，两者不是同一预算类型。

合并调用只记一次实际费用，并消耗一次学习额度。学习额度耗尽时，经验留在队列，原记忆可按旧触发规则单独更新，不悄悄扩大经验提炼额度；实验总额度仍覆盖所有请求。自进化停用不改变原记忆行为，也不阻止用户继续正常使用 Agent。

### 6.2 提炼输入与输出

输入包括当前请求、相关最终答复、实际调用参数、精选工具观察、必要的前后代码变化、已有事项及经验短索引。正文来自原存档和证据，来源 ID 从真实数据复制。

长输出优先取必要片段并附原文定位。关键事实无法在输入预算内同时提供时，候选标为信息不足，不根据摘要补造因果关系。

输出分为三部分：事项关联、经验增量、原记忆操作。只有当实际材料支持时才提炼方法；允许“排除了一种假设”的负面经验，要求明确实际观察和推导建议的区别。

提示词必须包含 add、update、deprecate 与空结果例子。update 必须指出哪一条原经验被修订，不能把新例外当作另一条相互矛盾的通用规则。模型不得输出 adopted、实际 hash、预算余额或用户确认等可信字段。

### 6.3 NoteStore 的最小改造

为 NoteStore 增加公开的 `apply_operations(ops: list[dict]) -> int`，内部复用现有 `_apply` 与索引重建。原 `update` 在自进化关闭时继续使用原协议。

后台维护适配层构造联合提取输入，解析 `memory_ops` 和 `lesson_deltas` 后分别调用 NoteStore 和 EvolutionStore。笔记模块不导入 SkillManager，学习模块不直接改笔记文件。

联合提示词说明操作方法由 Lesson 管理；记忆索引内已有相同项目事实时优先引用或补充来源。第一版不承诺解决所有历史笔记的语义重复，不进行一次性的全库自动迁移。

## 7. 两种经验的验证与采用

### 7.1 项目事实：先限定内容，再允许自动采用

自动采用只覆盖可通过本地规则核实的窄事实，例如：文档声明的命令位置、配置键确实位于指定文件、某命令在指定目录产生了给定观察。保存为“该版本下观察到……”，不自动提升为长期规范或根因结论。

fact_payload 只接受两种结构：`file_span` 保存文件路径、精确引用片段及来源；`command_observation` 保存原工具调用的完整命令文本、目录、实际退出码及精确输出片段。程序逐项比对原记录，并据此生成事实展示文字，不解析任意 shell，也不直接发布模型自行发挥的 observation。fact 的 recommended_action 必须为空；带操作建议的内容按 strategy 验证。

事实检查至少包括：来源可以读取、引用片段吻合、目录和仓库匹配、必要依赖文件的 hash 匹配。涉及命令成功时还核对真实退出码与错误标记；失败观察保留失败身份，同样可以成为事实。

“根因一定是代理”“以后都应该修改这个默认值”属于语义推导，不能仅因证据 ID 存在就走本地事实采用。超出规则可核实范围的候选进入 strategy 或 pending_review。

依赖文件变化时，相关事实转为 suspended，后续读取仍能看到历史记录，但不作为当前有效参考入口。优先检查明确依赖，避免任意无关文件变化让所有经验失效。

### 7.2 方法经验：先保留候选，再验证迁移

方法经验必须写清适用条件、建议行动、反例和来源。足够的独立案例只是允许提出核心修改；采用还需通过固定验证题，包括适用场景和相似但不适用的反例。

项目范围的方法可先作为单独 reference 候选进行小范围试用。没有验收规则的自由诊断保持待审，不由提炼模型自我打分后自动采用。

### 7.3 核心 Skill 修改：小步、有上限地搜索

每轮只针对一个明确问题生成最多 2 个候选，只改正文或参考中的一种。触发描述、准备脚本、工具 schema、模型和运行预算保持固定，减少无法归因的同时变化。

生成两个变体合并为一次额外模型调用，输出上限 4096 token，计入每日学习额度及本周期预算。只在已配置开发验证任务和评测额度时生成正文候选；没有评测条件则先累计经验，不花费请求生成无法检验的正文。

候选在公开开发题和反例上筛选，选择后冻结，再进入未见题验收。没有可重放的检查或可完成的人工判定时，不对核心正文自动切换默认版。

达到门槛后，配置为 auto 的项目由代码执行 adopt；不要求逐条人工审批。人工介入主要用于结果待审、经验冲突和范围扩展，而不是每次追加确定性项目事实。

## 8. 存储、加载与回退

```text
<项目根目录>/.mewcode/
├─ sessions/                         # 使用现有会话实际路径；此处仅示意
├─ context/                          # 继续使用现有状态和工具证据目录
├─ evolution/
│  ├─ index.sqlite3                  # runs/episodes/lessons/candidates/releases/jobs/budget
│  ├─ candidates/<candidate-id>/      # proposal.json、改动差异、验证来源
│  ├─ versions/<release-hash>/
│  │  └─ <skill-name>/               # 完整 SKILL.md、references、原 scripts/tools
│  └─ jobs/<job-id>/                 # 请求、完整响应、usage、失败原因
└─ evals/evolution/<batch-id>/        # 冻结计划、原始成绩、逐题轨迹与报告
```

实际会话存放位置由 SessionStore 决定，学习记录持有其真实路径。SQLite 只保存元数据与指针，不再保存一套完整工具原文；小段经过整理的经验正文属于新知识产物。

写入流程为：构建完整临时资源包 → 计算并核对 hash → 重命名成不可变版本目录 → 在数据库事务中更新项目采用指针。数据库事务比较原采用版本，防止两个学习任务相互覆盖。

加载顺序仍先按现有 project/user/builtin 规则选择原 Skill，然后以 `repo_id + skill_name + base_hash` 查询本项目采用版本。没有匹配项就使用原 Skill；用户手工修改原 Skill 后，旧候选不会静默覆盖新内容。

SkillManager 新增可选 release_resolver，在激活时解析资源根目录。已经开始执行的主/子运行固定其完整资源版本。

考虑到 shared Skill 可能长期保持激活，TUI 在下一次用户请求、构建 system/tools 之前调用 refresh_adopted。它只对采用版本发生变化的已激活 shared Skill 调用原 activate，保留原参数并重新准备一次事实；版本未变不刷新。独立运行中的 fork 继续使用原版本，不中途替换资源。

采用和回退只改变项目指针，不改 builtin 源文件。技能资源根目录、准备脚本相对路径、参考只读授权仍沿现有机制生效。回退也在未来激活或下一次安全请求边界生效，记录实际切换前后版本；不会每个模型轮次重新激活。

### 后续任务如何获得经验

自动采用的事实放入版本中的 `references/learned.md`，并更新原 `references/index.md`。激活输出与原 SkillReminder 可附最多 3 条、合计估算不超过 400 token 的参考标题、适用条件和路径。

参考正文依旧由 Agent 按需 read_file，不另建 reminder，不自动把全部经验塞入系统提示。后续评估同时检查“是否有相关经验、是否读取、是否正确使用、是否改变关键行动”；读取本身不等于收益。

初版每个 Skill 最多保留 30 条 active 经验，新增重复内容优先合并，有冲突则暂停采用。超过上限的新内容留在候选区，经过整理或撤回过时条目后再采用，避免参考随使用次数无限增长。

## 9. 一个完整运行例子

场景：Agent 维护一个同时包含声明文件和生成代码的仓库。此前直接修改生成文件，重新生成后改动消失，用户问题再次出现。

1. 本次任务通过项目文档和真实生成结果确认：接口声明位于哪个文件，生成入口是什么，哪些文件属于生成产物。
2. 运行结束后，收集器记录用户消息、文档观察、生成命令结果、文件变化和实际 Skill 版本。
3. 批量反思提议一条项目事实，以及“优先确认修改源与生成产物”的方法候选。两者分别标注来源和适用范围。
4. 本地代码核实事实指向的文件与观察，项目事实进入 reference 版本。方法候选等待独立案例或验证，不直接扩写通用正文。
5. 后续用户要求增加另一个字段。Agent 激活同一 Skill 时看见短参考入口，按需读取，并正确修改声明、生成代码、完成行为验证。
6. 外部验收检查新增字段、旧字段兼容、重新生成后行为仍成立，判断问题是否解决；同时比较无新增经验时是否出现只改生成文件的返工。
7. 相似反例是手工维护的源文件：有类似目录名但不属于生成产物，Agent 应依据实际约定处理，不能机械要求重生成。

这说明要证明的链路是“执行反馈形成项目经验 → 后续未见任务正确使用 → 问题更完整地解决”。它不是承诺该例子一定产生提升，也不把这个演示直接用作最终保留题。

## 10. 评估设计：证明闭环，而不只证明候选变了

本节既定义如何评价自主学习，也定义评测系统向进化器提供什么数据。评测是学习闭环的常规输入，不是只在开发结束后运行一次的报告脚本。

### 10.1 先区分四个问题

| 评估层 | 要回答的问题 | 验证方式 |
| --- | --- | --- |
| 工程正确性 | 记录、引用、去重、预算、加载和回退是否正确 | 本地固定 Provider + 真实存储/工具；不据此宣称能力提升 |
| 经验质量 | 自动经验是否被材料支持，有没有错误泛化 | 对候选及被过滤项抽样核对来源、适用条件和反例 |
| 任务收益 | 学到的内容能否帮助解决后续新问题 | 冻结版本后，当前版与进化版独立运行同一批未见任务 |
| 持续学习收益 | 多批学习是否继续有效，是否伤害旧能力 | 固定旧能力题 + 按时间推进的新任务序列 |

已有八题及其变体用于开发和历史回放，不能再次称作独立未见验收。不同题目、评分器、模型或调用上限的历史结果不混为一组成功率。

### 10.2 数据划分与顺序

1. **学习集：** 只向反思器提供真实开发轨迹和公开反馈，用于提炼经验。
2. **开发验证集：** 比较候选、暴露反例，允许反复用于开发；同源缺陷的改名版本留在同一分组。
3. **保留测试集：** 候选冻结后首次运行，结果不反馈给本轮优化器；看过轨迹后该批题转为开发材料。
4. **旧能力回归集：** 验证已有适用场景和不适用反例，不以它证明未见迁移。

划分单位是仓库/缺陷来源族，不能仅随机拆同一模板的文件名。第一阶段证明同仓库不同问题上的迁移；跨仓库迁移单独设组，未经验证不扩大经验 scope。

在持续学习实验中，对每一批未来任务都先用当时冻结的版本求解和评分，再允许读取该批反馈更新，避免先学到答案再测同一题。若同时跑对照，冻结对照的更新行为，其他设置一致。

### 评测数据进入进化器的规则

| 数据范围 | 进化器可直接使用什么 | 如何解释结果 |
| --- | --- | --- |
| 学习/开发评测 | 失败断言、观察、补丁、公开检查及实际轨迹 | 可反复学习；本题改进只说明开发修复 |
| 候选选择集 | 按预设策略开放的反馈 | 可用于筛选，因此后续不能称为独立测试 |
| 保留测试集 | 候选冻结期间不提供逐题反馈给生成器 | 采用策略读取成绩，最终报告记录迁移效果 |
| 旧能力回归集 | 原则上提供回归信号与必要定位 | 用于防止能力损害，不证明未见收益 |

保留测试的失败可以在本轮结束后转入下一轮开发材料，但该题及同源变体需退出未见集，下一轮另选保留题。这样进化能使用评测数据，也能保留可解释的效果证据。不能让同一题一边反馈给优化器、一边持续当作未见题。

数据转用通过新增数据集修订和来源族标记记录，不修改原运行的 split、评分版本或历史成绩。候选选择集即使名称中含 validation，也属于已经参与优化的数据。

### 结构化反馈至少包含什么

| 字段组 | 内容与用途 |
| --- | --- |
| 身份与版本 | run_id、case_id/revision、source_family、split、agent/Skill/tool/model/scorer 版本、assessment_revision |
| 结果 | solved 三态与各检查 passed/failed/unknown，原 accepted 及其判定口径 |
| 可行动信息 | 失败检查 ID、公开预期与实际观察、必要输出片段、相关调用及证据定位 |
| 过程 | 最终答复、修改差异、完整轨迹与工作区快照地址，引用已有产物而不复制所有正文 |
| 成本 | 请求、输入/输出/缓存 token、时间、已知费用与预算停止原因 |
| 归因 | 检查能确认的故障层，以及模型提出但尚未验证的归因假设，二者分别标记 |

只提供“0.6 分”无法说明应改哪里；只提供最终答复又会遗漏实际探索与失败过程。默认先加载失败分项和相关轨迹，必要时再读取相邻调用和完整结果；成功案例同样保留，用于保留有效行为与理解反例。

反馈中若确认属于环境不可用、工具运行时或评分器缺陷，当前循环暂停或转交对应问题，不自动把它写成 Skill 缺陷。归因不明时标为 undetermined，不根据一句反思就强制修改正文。

### 自主运行一个进化周期

1. 固定开发任务、当前版本、评分器和总预算，先运行或读取条件完全一致的当前版成绩。
2. 评测完成后发布完成事件，服务构造 LearningFeedback；进化器读取允许的数据和来源。
3. 模型提出一个明确缺口和有限 LessonDelta/Skill 候选；本地构建不可变资源包。
4. 评测系统用相同开发条件运行候选，再运行相应反例与旧能力检查。
5. 当前轮最佳候选冻结后，由同一评测系统调度独立验收，采用策略据完整报告决定是否采用。
6. 新版本进入下一周期；原始反馈和版本链保留。没有改善、候选无效、接口失败、结果待审或总预算耗尽时按原因停止。

第一版每周期最多 2 个候选，循环次数也需配置上限；默认不因一次失败自动增加新额度。基线复用以任务、评分器、模型、工具、预算、原始文件、记忆及 Skill hash 全部匹配为条件，否则创建新基线。

进化器可以建议优先复评的开发 case_ids，程序核对数据范围并补齐预设反例与回归项；独立验收集由评测策略选择。自主性体现在根据反馈选择优化方向、修改内容和必要的开发探测，不需要每次等待人工编写候选，也不让优化器通过只选择容易题来决定自己的最终成绩。

### 10.3 实验组

正式比较的必要两组是：

- **A：当前 Agent + 当前固定 Skill + 原自动记忆。** 不接收新的过程经验。
- **B：同一 Agent + 自动提炼并采用的 Skill 版本 + 相同原自动记忆。** 提炼使用的信息来自学习集。

求解测试任务时，两组的学习写入都冻结，知识目录彼此隔离。模型、通用工具、权限、上下文策略、输出上限、调用预算、任务初始文件和评分器版本一致；只有进化资源及其必要参考入口不同。原自动记忆的学习阶段快照相同；其中已经存在等价经验时如实记录知识重叠，不能删掉基线知识制造收益。

需要解释机制时再增加 **C：相同学习材料经人工提炼的经验**，判断瓶颈是经验价值还是自动提炼质量；**D：无目标 Skill** 只用于解释 Skill 本身价值。C/D 属于可选消融，不列为第一批必跑组。

单轮候选采用时，A 是最近已采用版本，B 只增加该轮改动。评估整个自主学习系统时，A 则固定为学习开始前的版本，B 使用完整学习阶段得到的版本。两种实验分别报告，不能把累计收益归因于某一次正文修改。

测试开始前冻结 task manifest、源代码、Skill 与所有资源 hash、模型和参数、组别顺序、记忆快照、评分版本。按题交替组别顺序，重复运行记录种子（接口支持时）及无法固定的随机性。

### 10.4 “解决问题”的主指标

每项任务最终记录三态 `solved=true/false/null`，独立保存功能、验证、范围与交付分项。现有 `accepted` 原值保留，若采用新的统一判定则显式记录为新 scorer_version，不覆盖原档。

| 任务 | 解决标准 |
| --- | --- |
| 修复 | 目标行为和必要保留行为通过、修改范围符合要求、实际执行必要验证、给出可用交付说明 |
| 诊断 | 机制解释有事实支撑、必要的区分性观察齐全、结论与公开约定一致、给出有边界的处理建议并遵守修改范围 |
| 普通开发 | 公开需求的外部行为通过、必要兼容行为成立、实际验证与交付完整 |

预算耗尽但代码已正确时，功能分项可以通过，交付完整度仍单列未完成。模型自报完成、工具退出码 0、引用 ID 存在都不能独自决定 solved。

自由诊断没有可靠的全自动判定时，保留 null，交由不看组别的人工按预先固定规则核对。自动规则只检查可以确定的事实；不靠关键词或类别标签替代根因判断，也不让提炼模型兼任最终裁判。

主报告列 `已解决/未解决/待判定` 的数量及分母，任何待判定存在时不输出无条件的总体成功率。配对只在判定明确且条件相同的任务间比较，列新增解决、反向退步、共同解决、共同未解决。

### 10.5 次指标与总成本

- 后续任务中的同类问题复发率、保留行为回归、验证执行率和最终交付完整度。
- 经验支持率、错误泛化率、有效经验使用率；支持率同时检查来源与语义，不能只检查链接是否存在。
- 请求、输入/输出/缓存 token、实际时间、工具调用，区分求解、提炼、候选验证与评测开销。
- 总成本为原任务成本 + 提炼成本 + 候选验证成本 + 后续求解成本。两组共有的原记忆成本照实计入，合并调用只记一次。
- 给出单位新增解决问题的增量成本；新增解决数小于等于零或存在未判定时不计算该收益比。摊销任务数与价格未知时留空。

有单价时按接口实际计费口径核算货币成本，不能将全部输入 token 当成未缓存价格，也不能从 token 减少直接声称更省钱。记录单价与币种；无单价时只执行经配置授权的请求上限，费用标为未知。

小样本报告逐题结果和重复运行分布，不宣称稳定生产提升。若后续有足够独立任务，置信区间以任务族为单位计算，不能把同一题的多次运行当作多道独立题。

### 10.6 采用门槛与停止条件

项目事实只在可机器核实的窄范围内自动采用。方法或正文候选的工程采用门槛预先固定为：

1. 来源和资源检查通过，开发反例未产生范围或保留行为回归。
2. 所有会影响采用判断的自由诊断均已完成判定；pending 不作为有利结果。
3. 正式测试中，相对当前版至少在两个独立问题上增加解决，且没有独立问题出现净退步；重复运行的不一致要逐题披露。
4. 必要验证和完整交付不退步，学习加求解的总开销在事先配置额度内。

这是项目内采用策略，不是统计显著性结论。若只发现同等解决质量下更省，可另记效率候选，不能据此宣称解决问题能力提高。无法满足门槛就保留当前版或收窄经验适用范围。

每轮最多两个候选、一次保留集验收。发现题目约定或评分器缺陷时保存原批，修正规格并换版本，不静默改原分数后继续优化。接口错误或预算到限停止批次，是否重跑由新的预算配置决定。

## 11. 运行预算与实验规模

新增配置建议挂在现有 Config 的 `evolution` 字段，旧配置默认 mode=off。开启后可选 observe（只记录）或 auto（在预算内反思并采用满足条件的版本）。

```yaml
evolution:
  mode: auto
  scope: project
  batch_runs: 3
  max_lessons_per_batch: 3
  learning_calls_per_day: 2
  reflection_input_tokens: 12000
  reflection_output_tokens: 2048
  max_candidates_per_cycle: 2
  max_rounds_per_cycle: 1
  candidate_calls_per_cycle: 1
  candidate_output_tokens: 4096
  auto_adopt_facts: true
  auto_adopt_body: false
  evaluation_request_limit: 0
```

`evaluation_request_limit: 0` 表示自动提炼可以按配置工作，但完整候选模型评测尚无额度。核心正文自动采用在相关评测能力与预算启用后再打开；auto 不代表无限调用。

| 档位 | 目的 | 固定规模与最多新增调用 |
| --- | --- | --- |
| 本地接线 | 验证完整数据流与版本生命周期 | 固定 Provider、真实本地工具，0 次远程模型调用 |
| 最小真实试验 | 检查自动学到的经验是否实际被后续任务使用 | 最多 1 次反思，2 道未见题 × A/B × 各 1 次，每任务最多 15 请求，合计最多 61 次；学习轨迹优先复用已授权产生的开发材料 |
| 正式验收 | 检查问题解决和反例表现 | 冻结后 5 道未见题，中等/困难=3:2，A/B 各重复 2 次，最多 300 次求解请求；提炼与开发筛选另列，不混在该上限内 |
| 持续学习扩展 | 观察多次更新及旧能力保持 | 每批先定义任务数、组数、学习/求解额度和终止规则，再运行 |

最小试验只作为可行性结果，不能替代正式采用门槛。5 道正式题仍是小规模工程验收；扩大统计结论需要增加独立任务，而不只是重跑原题。

每天的学习额度和每个实验的总额度都在调用发出前预留，所有重试、摘要及合并维护调用计入对应总额度。提炼格式错误不自动追加修复请求；保存原响应，等待下次明确处理。反思用量、候选生成用量和后续求解用量分别标记，不能只报其中最便宜的一段。

第一版评测适配器关闭隐式自动重试；需要重试时必须先经过共享额度检查。额度记录同时保存估算上限和接口实际 usage，未知用量不补零，结果未知的在途请求按已消耗一次处理。

以上是未来运行档位，不是本次调用授权，也不承诺某档满足人民币 3 元。实现后可一次配置一个周期的上限，在该范围内自主运行，避免每条经验都询问确认。

## 12. 可靠性与最小边界

工程上优先保留四条边界：经验有来源，更新有版本，评测与学习分开，所有新增调用有上限。

学习器只生成候选文本，不在主任务之外任意执行模型给出的验证命令；必要探测沿现有命令权限在适当任务副本中执行。用户要求、项目明确约定和当前事实优先于历史经验。

数据库记录待处理/处理中/完成/失败/结果未知，重复入队使用同一 run_id 去重。进程退出时记录未完成维护工作；Provider 结果未知时不自动再次扣费重发。SQLite 事务解决本地多会话的额度与发布竞争。

候选资源采用前核对文件范围、来源与内容 hash。第一版只自动变更 Markdown，复制原脚本但不改其内容。旧版本和原始轨迹保留，撤回经验与回退版本都不删除历史。

现有会话有 30 天清理逻辑。活动经验与保留回退版本仍引用的会话，需要通过 SessionStore.gc 的可选 protected_sessions 参数保护；调用方提供 ID，记忆模块不依赖学习模块。不再被活动经验或保留版本引用的会话继续按原清理规则处理，不复制整套原文到学习数据库。

默认保护当前版本和最近两个可回退版本的来源。更早版本仍可保留资源与差异，但回退前需重新检查来源及当前适用性。报告同时记录学习目录大小与因来源保护而延长保留的存档大小。

不额外建设复杂权限体系或通用事故平台，继续使用已有权限、证据、Hook 和会话隔离能力。

## 13. 分阶段实施任务

按最新顺序，先将 E6 中独立的评测能力按[基座设计 B1～B7](2026-11-09-evaluation-foundation.md)完成，包含现有评测来源、三态反馈与前端展示，不等待 evolution 模块。随后推进 E1 的学习来源整理、E2 的反馈提炼、E3、E4、E5，补齐 E6 的学习闭环回归后进入 E7。E1 的开放会话关联、E2 的联合记忆路径可随后补齐。每项统一包含改动文件、接口、验证和完成条件；生产收益只有在 E7 中获得实际数据后才能填写。

### E1：可恢复的运行片段与来源索引

**当前子范围：评测来源学习队列。** 先用已有 `LearningFeedback` 登记“分析某份评测结果”的任务，不复制原评价和证据，也不接入模型提炼。开放会话采集及下面的 RunSlice 接线继续保留为后续工作。

**队列接口：** `LearningCollector.sync_batch/list_jobs/claim_next/feedback` 与 `EvolutionStore.register/claim_next/finish`；`learning_feedback` 支持指定评价修订，默认最新且始终检查当前用途。队列元数据与评测索引共用 SQLite，评测与运行时不依赖真实学习消费者。

- [x] 批次结束、人工复核、用途变更时同步；支持历史手动同步，登记和查询不调用模型。
- [x] 只允许公开且已判定的真实反馈待分析；待审、无评价、保留数据及固定响应演示记录跳过原因。
- [x] 按运行与评价修订去重，新修订替代旧待办；已完成分析留档，同题重复与修订不增加来源族。
- [x] 串行领取、处理结果登记和重启状态保留；失败或未知结果不自动重发。前端展示状态、原因、原运行和空的提炼结果。

**验证：** 原验收命令下全量回归 1020 项通过，包含 20 项队列检查；评测与队列相关回归共 38 项通过。复查修正了失效队首中止、旧时间残留、重启补漏、来源族不一致及演示清单重导入误判。浏览器覆盖筛选、详情、跳转和用途撤回；原成绩、请求记录及 604 个历史产物未变，无新增付费模型请求。额外 UTF-8 模式下的既有 Hook 编码兼容问题未在本次修改，详见[评测系统说明](../../evaluation.md)。该队列子范围不包含开放会话采集；后续评测提炼进度见 E2。

**开放会话后续范围：**

**文件：** 扩展现有 evolution/model.py、store.py、collector.py，增加运行片段及来源索引；修改 agent/loop.py、subagent/runner.py 的可选观察接线、memory/session.py 的可选来源保护，以及 TUI 装配；新增 tests/test_evolution_collection.py。

**接口：** 产出 RunSlice、SourceRef、SkillVersionRef；实现 EvolutionCollector.begin/observe/finish 和 EvolutionStore.add_run/pending_runs。

- [ ] 先写回归：追问结束不成为成功样本；父子运行和恢复重复导入不能增加独立来源；压缩后仍可读取原消息和证据；受引用会话不被默认 GC 清理。
- [ ] 运行 `.venv/Scripts/python.exe -m pytest tests/test_evolution_collection.py -q` 确认新能力缺失导致失败。
- [ ] 在 SessionStore.record_event 中追加 `t=evolution_run` 标记，数据库建立其索引；跳过压缩重写造成的重复 message_id。记录不改变发送到 Provider 的消息。
- [ ] 重跑新增检查及 `tests/test_session.py tests/test_skill_tracking.py tests/test_subagent_runner.py`。

**完成条件：** 只用真实运行事实可定位一个主任务及子运行的完整材料；mode=off 与未提供观察器时行为兼容。

### E2：有预算的一次联合提炼

**当前子范围：评测反馈学习分析器。** 已接入 `analysis.prepare_input` 和 `reflection.analyze_job`，复用队列资格、公共反馈、工具时间线和产物接口；每个队列项最多一次提炼。新版选择失败、修改和后续执行的连续窗口，模型只提交来源 ID，由程序从冻结输入回填原文；单案例可以提出限定范围的待验证假设。未知 ID 保留为拒绝项，不自动采用；格式错误和中断不重试。CLI 默认只准备材料，真实模式必须显式指定一次调用额度；原前端可并列查看旧报告和新版材料，并定位来源。首轮旧协议两题各提炼一次，共 2 次请求、60,769 token，0 条经验候选通过引用校验；独立的零调用复核已纠正首题 1 条解释的误拒绝，原报告和成绩保留。本次新版通过本地接线与兼容性验收，没有新增真实提炼，尚无学习收益证据。详细范围及验收见[学习分析计划](2026-11-11-evaluation-learning-analysis.md)。

**完整 E2 后续范围：** 开放会话与记忆联合维护、按批合并提炼仍按下列事项实施；当前子范围完成不代表完整 E2 已完成。

**文件：** 新增 evolution/reflection.py、policy.py、memory/maintenance.py；修改 memory/notes.py、config.py、tui/app.py；新增 tests/test_evolution_reflection.py。

**接口：** 消费 E1 的片段、E6 的 LearningFeedback 与原记忆请求，产出 ReflectionResult；公开 NoteStore.apply_operations。

- [ ] 先用计数 Provider 验证：两个维护触发同时满足时只有 1 次调用；评测反馈直接入队且相同修订不重复处理；保留题不进入学习视图；纯问答不触发经验；超额不调用；格式错误不重试。
- [ ] 运行 `.venv/Scripts/python.exe -m pytest tests/test_evolution_reflection.py -q` 确认失败。
- [ ] 实现联合 JSON 协议、有限来源选择、前置额度预留和收齐后落盘；保留旧 NoteStore.update 兼容路径。
- [ ] 重跑新增检查及 `tests/test_memory_wiring.py tests/test_skill_eval_recording.py`。

**完成条件：** 同一批来源最多提炼一次，可输出空候选；所有实际调用有 usage 或明确未知状态。

### E3：经验整理、事实核实与共性计数

**文件：** 新增 evolution/curation.py；补充 model.py、policy.py、store.py；新增 tests/test_evolution_curation.py。

**接口：** 消费 LessonDelta、SourceRef 与 Episode；产出 checked Lesson 或具有明确拒绝原因的候选；实现 validate_lesson、independent_support。

- [ ] 先覆盖 add/update/deprecate、同事项三次重试、父子重复、错误证据引用、事实与推导混淆、依赖文件变化与有效失败观察。
- [ ] 运行 `.venv/Scripts/python.exe -m pytest tests/test_evolution_curation.py -q` 确认失败。
- [ ] 实现增量存储与两个窄事实核实器：文件/片段定位，以及带目录与退出码的历史命令观察；策略推导只形成候选。
- [ ] 重跑新增检查和 `tests/test_context_evidence_unified.py tests/test_context_recovery.py`。

**完成条件：** 三次重试不计为三个案例；来源存在不等于结论正确；旧观察和当前适用性分别保留。

### E4：不可变经验版本与原 Skill 加载接线

**文件：** 新增 evolution/releases.py；修改 skills/manager.py 的可选 resolver、skills/model.py 的参考短入口、tui/app.py 的请求边界刷新、commands/builtins.py 和 commands/base.py 的本地管理入口；新增 tests/test_evolution_releases.py。

**接口：** 消费 checked Lesson 与原 Skill 资源，产出 reference Candidate 和 release；实现 build_candidate、resolve_release、refresh_adopted、adopt、rollback。

- [ ] 先覆盖原层级优先、base_hash 变化、项目隔离、激活中版本稳定、参考只读授权、准备脚本定位、回退后重新激活。
- [ ] 运行 `.venv/Scripts/python.exe -m pytest tests/test_evolution_releases.py -q` 确认失败。
- [ ] 构建完整资源版本；在事务中变更采用指针；在未来激活或下一次用户请求前刷新已激活实例，同版本不反复准备。
- [ ] 重跑新增检查和 `tests/test_skill_manager.py tests/test_skill_deactivation.py tests/test_skill_reference_permissions.py`。

**完成条件：** 一条核实的项目事实能自动进入后续 Skill 参考，而原 Skill 源文件及当前实例不被改写。

### E5：小规模核心候选生成与采用策略

**文件：** 补充 reflection.py、curation.py、policy.py；新增 tests/test_evolution_candidates.py。

**接口：** 消费日常共性经验组或有效开发评测反馈，产出最多两个 body/reference Candidate；采用决策消费 EvaluationService 的冻结报告，实现 adoption_allowed 的纯函数契约。

- [ ] 先覆盖：案例数量不足、分组原因不同、只改一种资源、基线资源变化、待审结果、质量退步与超出预算。
- [ ] 运行 `.venv/Scripts/python.exe -m pytest tests/test_evolution_candidates.py -q` 确认失败。
- [ ] 实现有限候选生成和文件增量构建；测试候选的资源 hash；把学习来源与待评测任务清单分开。
- [ ] 将第 10.6 节的预设门槛实现为可纯本地回放的 policy，不让模型输出 adopted 决策。

**完成条件：** 日常三来源或一次有效开发失败只触发候选生成；没有符合门槛的报告就不会采用正文候选。

### E6：统一评测系统、反馈契约与三态报告

**文件：** 新增 evaluation/model.py、runner.py、service.py、backends.py 和 scripts/eval_evolution.py；将现有脚本的通用执行内核及 SkillEvalCase 提取为公共实现，原脚本保留兼容调用；新增 tests/test_evolution_evaluation.py。

**接口：** 先实现 EvaluationService 的 submit/result/learning_feedback/compare 和本地 Backend；再让 evaluate_candidate 通过该接口调度，内核仍沿用原 run_one 语义并显式传 diagnostic_policy；报告保存新 solved 及原 accepted。

- [ ] 先覆盖：参考修复通过、原始缺陷失败、反例有效、A/B 资源隔离、学习/测试分离、待审汇总、请求总上限、反馈版本及原档保护。
- [ ] 运行 `.venv/Scripts/python.exe -m pytest tests/test_evolution_evaluation.py -q` 确认失败。
- [ ] 第一段先用固定 Skill 跑通单次评测、分项反馈和数据视图，确保进化器能直接读取开发结果；旧脚本输出与原评分口径兼容。
- [ ] 默认仅生成 manifest；显式真实运行才创建远程 Provider；收齐文本后写响应，失败保留原始信息；外部平台通过 adapter 接入。
- [ ] 本地跑完整“学习→候选→两组求解→判定→采用/拒绝→回退”演示；重跑原评分与记录器兼容检查。

**完成条件：** 开发评测数据自动成为学习输入，候选通过同一评测系统复评；本地能走完闭环，评分缺陷、未完成与待审不会被包装为效果提升。

### E7：真实学习与未见任务验收

**文件：** 新增本章独立评测 manifest、数据与 report；按证据更新采用记录，不更改旧 Phase 15 成绩。

**接口：** 消费 E1～E6 的完整实现与明确配置的调用额度，产出逐题结果、总成本与采用决定。

- [ ] 先完成最小真实档：从学习集自动提炼，冻结后运行两道未见题的 A/B，最多 61 次新增请求。
- [ ] 核对经验是否实际可见、被正确使用，以及是否影响解决结果；无使用则先定位读取和适用性问题，不直接扩写正文。
- [ ] 可行性通过后，再按独立预算运行五题正式档和必要的旧能力回归。
- [ ] 按预设门槛采用、收窄范围或保留当前版；如实披露反向退步、未知费用和样本限制。

**完成条件：** 有完整可复核的自主学习链路与未见任务结果；只有获得数据后才能写“提高了多少”。

### 本地关键验收样例

以下测试分别对应 E3 和 E5 的核心逻辑，演示目标断言；完整测试数据由对应任务按上述类型构造，不以单元测试代替真实模型效果。

```python
def test_retries_do_not_create_independent_support():
    from mewcode.evolution.curation import independent_support

    # 实现时使用完整 Episode；这里构造的字段必须与第 5 节模型一致。
    from mewcode.evolution.model import Episode, SourceRef

    source = SourceRef(
        session_path="session-1.jsonl", run_id="r1",
        message_ids=("msg-1",), evidence_locators=(),
    )
    episode = Episode(
        id="ep1", anchor_source=source, run_ids=("r1", "r2", "r3"),
        source_family="issue-1", boundary_status="closed",
        outcome="unknown", outcome_sources=(),
    )
    assert independent_support((episode, episode)) == 1
```

```python
def test_pending_assessment_does_not_allow_adoption():
    from mewcode.evolution.policy import adoption_allowed

    # 此纯函数随 E5 实现；输入只使用已冻结报告的确定分项。
    assert not adoption_allowed(
        additional_solved=2,
        independent_wins=2,
        regressions=0,
        pending=1,
        scope_regressions=0,
        validation_regressions=0,
        within_budget=True,
    )
```

`adoption_allowed` 的完整关键字参数即上述七项；只有 pending=0、各类 regressions=0、independent_wins>=2、additional_solved>0 且 within_budget 时返回 True。完整回归还必须验证门槛恰好满足、质量下降与重复运行不一致等组合。

## 14. 交付物与面向结果的表述

每次学习周期留下五类可查看材料：来源片段、经验增量、候选差异、冻结评测与采用决定。用户可以通过本地 `/evolve status` 查看当前版本与待处理原因，`/evolve run` 处理有额度的积压，`/evolve rollback <skill> <release>` 回退指定版本。命令接入现有 CommandRegistry，不产生额外 LLM 调用。

这些本地管理命令与 E4、E6 一起接入 `commands/builtins.py` 和 CommandEnv，并覆盖参数错误、无额度、无匹配版本。评测数据通过基座的统一控制台查看，不为学习管理再建第二套前端。

最终可形成的项目叙事是：

> 将 Coding Agent 的任务轨迹转为带来源和适用条件的项目经验，构建自动提炼、候选验证和版本采用闭环；在冻结模型与工具的未见任务对照中，以实际解决问题和总成本验证学习收益。

实际面试数据应填入“新增解决 X/Y、反向退步 Z/Y、待审 U、学习成本 A、后续求解成本 B、任务与重复次数”。若只有工程闭环完成，就只报告工程能力，不预写成功率或生产收益。

## 15. 设计依据与检查入口

本方案借鉴已有研究与工程实践，模块命名、触发门槛和采用策略是本项目的工程选择：

- [ACE 论文](https://arxiv.org/abs/2510.04618)：经验条目、增量更新及生成/反思/整理分工。本项目将整理优先落成本地规则，不要求每条经验经过三次模型调用。
- [GEPA 论文](https://arxiv.org/abs/2507.19457)：根据实际执行反馈提出并比较候选。本项目第一版采用有预算的小规模候选，不声称实现完整 Pareto 搜索。
- [gskill 项目说明](https://gepa-ai.github.io/gepa/blog/2026/02/18/automatically-learning-skills-for-coding-agents/)：仓库相关 Skill 的自动学习，以及训练、验证、测试分离。其公开收益不直接作为本项目预期收益。
- [Opik 项目](https://github.com/comet-ml/opik)、[自托管说明](https://www.comet.com/docs/opik/self-host/overview)：平台能力与当前 Windows 本地部署依据；实际接入时固定服务端与 SDK 的兼容版本。
- [现有 Skill 设计](../../phase-15/spec.md)、[实施计划](../../phase-15/plan.md)：本设计在已有人工经验修订能力上扩展，未将旧章节追溯标记为已实现自进化。
- [当前迭代记录](../../phase-15/problem-first-iteration.md)：历史题、分项支持、总验收及费用的解释边界。
- [运行循环](../../../src/mewcode/agent/loop.py)、[自动记忆](../../../src/mewcode/memory/notes.py)、[Skill 管理](../../../src/mewcode/skills/manager.py)、[任务评测](../../../scripts/eval_skills.py)：实施前复核实际接口，避免设计重复入口。

本文档完成时应检查：E1～E7 是否覆盖完整闭环，事项与会话 ID 是否区分，记忆提取是否合并，参考是否有实际读取路径，评测是否保留待审，所有调用是否有额度，以及采用后能否通过原 Skill 入口使用和回退。
