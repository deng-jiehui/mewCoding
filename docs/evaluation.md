# 评测系统使用说明

评测基座复用 MewCode 的 AgentLoop、工具、证据存储与原评分器。它负责运行、记录、查看、复核和比较，并可从开放的评测反馈中提炼待验证经验；Skill 自动改写与采用将在后续接入。

## 打开与启动

当前已启动：

- 评测控制台：<http://127.0.0.1:8765>
- 本地 Opik：<http://127.0.0.1:5173>

从项目根目录启动控制台：

```powershell
.venv\Scripts\python -m pip install -e ".[evaluation,opik]"
.\scripts\start_evaluation.ps1
```

首版按项目源码运行，题库和评分脚本仍来自当前仓库，不提供脱离仓库的独立安装包。普通 `mewcode` 不必安装或启动 Web、Opik。

如需重新准备 Opik：

```powershell
.\scripts\setup_opik.ps1 -UseMirror
```

脚本固定官方 `2.2.143-7434` 源码与镜像标签、SDK `2.2.143`，使用独立 Compose 项目 `mewcode-opik`；镜像来源覆盖仅在本项目生效。省略 `-UseMirror` 使用官方来源。实际部署文件位于 `.mewcode/services/opik/`，已有用户容器不受脚本管理。Opik 的持久数据保存在该 Compose 项目的独立卷中。

默认 Opik API 为 `http://127.0.0.1:5173/api`。可通过 `MEWCODE_OPIK_URL` 和 `MEWCODE_OPIK_PROJECT` 覆盖地址和项目名。控制台默认只监听本机，当前版本面向本机单用户使用。

## 使用流程

1. 在“实验”中导入历史目录；重复导入按来源去重，只读取原文件。当前八题十六次真实运行已导入。
2. 在“任务集”查看题目、难度、公开要求、修改范围与修订指纹。支持原有 v1、v2、iteration，以及本地装配的 SWE-bench Lite 小样本。
3. 点击“新建实验”，选择题目、版本、重复次数、执行方式和请求上限。创建计划只冻结代码、题目、模型参数、评分器与 Skill 资源，不调用模型。
4. 核对计划后点击“启动冻结计划”。真实模式会消耗模型额度；固定响应只验证接线，不证明 Agent 的真实解题能力。
5. 实验串行执行，每道题使用独立工作区。模型请求、摘要和重试共用单题与全批额度；查询页面、比较、复核和同步不会新增模型调用。
6. 打开运行详情，核对任务、最终答复、完整模型输入输出、工具执行、证据、Skill 与压缩状态、diff、评分和用量。
7. 在“待复核”追加结论和理由；原评价保留。在“对照”逐题查看；缺少冻结条件的历史结果仅供参考，不形成正式胜负。
8. 点击“同步 Opik”，将这次执行的已有轨迹和结果上传到本地 Opik；“Opik 轨迹”页直接读回，无需打开其界面。失败只改变同步状态，可单独重试。
9. 在“学习反馈”选择数据用途。development、regression 可输出反馈；held_out、unassigned 返回 withheld。历史导入默认不开放学习，需要明确指定用途。
10. 在“学习任务”查看分析队列、跳过原因、评价修订和原运行。批次结束、人工复核、用途变更时自动同步，历史记录也可手动同步；登记不调用模型；详情可准备分析材料并查看提炼结果。

## 结果如何理解

- 执行结束与解决问题分别记录；功能通过但未完成交付仍保留功能分项。
- 通过、未通过、待复核、无法判定分别展示。待审不计失败，也不计通过。
- 原 `accepted` 不被复核改写。人工复核新增评价修订；两组的来源或修订不一致时不计算正式胜负。
- Opik 中未知的 solved 分数不提交零分。复核后的确定分数按评价修订记录，例如 `solved.r2`。
- 不完整的 usage 和费用显示未知；固定响应的 token 是合成用量。当前没有价格配置入口，不保证人民币预算，真实请求受到次数上限约束。
- 历史记录未采集的时间、版本或产物会显示“未记录”；不根据当前代码补造历史事实。旧文本增量只在展示时合并，原档不变。

## 页面与接口

六个主入口为实验、任务集、逐题对照、待复核、学习反馈、学习任务。运行详情包含十个页签；完整模型调用可以定位相关工具步骤和证据产物。大正文按需加载，原文件可下载。实验提供 JSON、CSV 和 Markdown 导出。

核心 API：

| 接口 | 用途 |
| --- | --- |
| `GET /api/suites` | 题库与修订 |
| `POST /api/imports` | 只读导入历史目录 |
| `POST /api/batches/plan` | 创建冻结计划 |
| `POST /api/batches/{id}/start`、`stop` | 显式启动或停止 |
| `GET /api/batches/{id}`、`export?format=md` | 批次详情和导出 |
| `GET /api/runs/{id}` | 完整运行与评价修订 |
| `GET /api/runs/{id}/calls/{call}` | 实际模型请求、返回、工具和证据关联 |
| `GET /api/runs/{id}/timeline` | 分页 requests、events、tools |
| `GET /api/runs/{id}/diff` | 初始版本到最终文件的差异 |
| `GET /api/artifacts/{id}`、`download` | 已登记产物预览与原文件 |
| `POST /api/comparisons` | 核对条件后逐题比较 |
| `POST /api/runs/{id}/assessments` | 追加人工复核 |
| `GET /api/runs/{id}/learning-feedback?assessment_revision=1` | 指定修订的学习反馈，省略参数取最新；始终检查当前用途 |
| `POST /api/batches/{id}/learning-sync` | 同步本批学习任务，不重新运行评测 |
| `GET /api/learning/jobs?batch_id=...&status=pending` | 学习任务列表、状态计数与来源族数量 |
| `GET /api/learning/jobs/{id}` | 调度记录、原运行关联、反馈与已保存的分析报告 |
| `GET /api/learning/jobs/{id}/input` | 准备有限分析材料，不领取任务或调用模型 |
| `POST /api/batches/{id}/sync` | 同步已有结果到 Opik |
| `GET /api/runs/{id}/trace`、`spans` | 根轨迹与分页调用步骤 |
| `GET /api/batches/{id}/opik-items?variant=baseline` | 分页实验项 |

同进程入口为 `EvaluationService`，窄契约见 `evaluation/backends.py`。平台接口没有注册为主 Agent 的模型工具。

## 存储与停止

本地索引与复核修订：`.mewcode/evaluation/index.sqlite`。新批次的源码快照、日志、原始成绩和报告位于 `batches/<batch-id>/`；证据和会话复用任务副本中的原有存储，不复制第二套正文。

服务停止、执行进程退出或服务重启后，遗留任务标为中断，已保存产物可继续查看。第一版不提供原地断点续跑，不自动重发任务；重跑需创建新计划。导入历史仅登记原路径，因此移动或删除原目录会使相应产物不可读取。

## 学习队列

队列中的一项是“分析某次运行的某版评价”的学习任务。它持有 `run_id`、`assessment_revision` 和 `source_family`，通过评测服务读取材料，不复制评价、轨迹或证据正文。

| 条件 | 处理 |
| --- | --- |
| 用途允许且评价为 passed / failed | 待分析 |
| pending_review | 跳过，等待人工复核 |
| unavailable 或无评价 | 跳过，等待有效评价 |
| held_out / unassigned | 跳过，尚未开放学习 |
| 固定响应演示 | 跳过，不能当作真实能力经验 |

评价状态与材料开放状态分别检查；材料可读取不代表评价已经确定。同一运行与评价修订只登记一次；新评价会生成新任务，并替代尚未开始的旧任务。已完成的分析保留，后续提炼器需要根据修订更新经验。同题的不同组、重复运行和评价修订共享来源族，不增加独立案例数量。

用途变更会重查未消费任务，重新开放时复用原任务 ID，清理未消费尝试的开始和结束时间；失败分析不会自动重试。消费者每次读取材料仍检查当前用途和最新评价；读取前失去资格的领取会释放，并继续查找后续待办。已真正开始分析的任务保留实际处理状态，不能用“已跳过”掩盖一次可能已经发生的分析。

调度记录保存在同一 `.mewcode/evaluation/index.sqlite` 的 `learning_jobs` 表。后续消费者使用 `EvaluationService.learning.claim_next()` 串行领取，通过 `feedback(job_id)` 读取材料，再用 `store.finish(job_id, result_ref=...)` 或 `error=...` 提交结果。没有可提炼经验也可完成；重启保留分析中状态，并补齐已保存成绩但尚未入队的本地批次，未知结果不自动重发。现已接入一次提炼消费者，处理结果显示在原学习任务详情中。

## 学习分析器

在“学习任务”打开详情，点击“准备分析材料”即可查看解决与交付状态、工具错误观察及来源片段；该操作不消耗模型额度。新版 `learning-input-v2` 围绕显式失败、文件修改和相邻命令选择连续窗口，并保留收尾记录，最多选取 16 条工具结果；同时提供评分、公开题面、答复及补丁预览，不重复发送完整请求历史。工具正文直接呈现解码后的原文，窗口、遗漏数量及截断均明确标注；未展示验证不等于未执行验证。已有报告可通过“预览当前版本材料”查看新输入，原报告及其冻结输入继续保留。

真实提炼复用现有 Provider，每个队列项最多一次请求。模型区分 Agent、Skill、工具、评测和环境层，输出观察及经验候选；单条轨迹可以提出限定范围的待验证假设，并说明适用条件、建议动作和例外。新版 `learning-analysis-v2` 只让模型填写来源 ID，程序从本次冻结输入回填原文、定位和截断状态；未知 ID 拒绝整条提议，不增加修复调用。详情可直接定位来源片段。来源可定位不代表结论受到原文支持，语义正确性和迁移收益仍未验证，不自动改写或采用 Skill；材料不足时可返回空候选并说明原因。旧版报告继续读取原有 quote，独立复核仍逐字核对序列化文本及一次 JSON 解码后的原字段，不改写原档。

从项目根目录准备指定任务的材料：

```powershell
.venv\Scripts\python -m mewcode.evolution.cli --job-id <学习任务ID> --output .mewcode/evaluation/checks/learning-input.json
```

真实分析需明确配置和额度：

```powershell
.venv\Scripts\python -m mewcode.evolution.cli --job-id <学习任务ID> --real --max-calls 1 --config mewcode.yaml --model gpt-6-luna --max-tokens 3072
```

输入、提炼请求、完整响应与报告保存在 `learning/<job_id>/input.json`、`request.json`、`response.json`、`report.json`。响应收齐后记录，不落逐字 TextDelta。提炼请求和用量单独记录，不加入原求解批次的请求计数；费用无单价时仍为未知。格式错误、响应中断和失败均不自动重试；同一任务不可重复消费，评价更新需建立新修订任务。

首轮旧协议已按用户授权对两道既有开发样本各运行一次真实提炼：`gpt-6-luna` 共 2 次请求、60,769 token，费用未知。两项分析均完成，原报告保留 3 条解释、0 条通过引用校验的经验候选；首题工具原文的 JSON 转义曾造成 1 条解释误拒绝，已由独立的零调用引用复核标出。第二题候选仍有原文差异，继续拒绝。旧材料及报告位于 `checks/learning-analysis-20261111/` 和对应 `learning/<job_id>/`。

本次新版只进行本地固定响应验证，并为两道真实样本准备新输入，没有重新求解、评分或提炼，新增真实模型调用为 0。相关回归 53 项、全量回归 1079 项通过，桌面与 390 像素窄屏通过展示核对；1358 个历史文件及原批次、运行、评价和请求记录的内容摘要未变。服务重启会重新登记跳过项，学习队列表的摘要因此变化，不能将其表述为整个数据库未变；原两项分析仍为 completed。验收材料位于 `checks/learning-input-v2-20261111/`。这些检查证明新版接线与兼容性可用，尚未证明真实提炼质量或任务解决率提高；接口与实现详见[学习分析计划](superpowers/plans/2026-11-11-evaluation-learning-analysis.md)。

## SWE-bench Lite 小样本

本轮仅接无 Skill 基线，复用现有 AgentLoop、文件工具、执行记录和请求额度。文件工具操作宿主中的独立仓库副本，`run_command` 在挂载同一副本的 Linux 容器中执行，使用预装的 `testbed` 环境。系统环境块分别说明宿主文件路径和容器命令路径。

当前装配官方 Lite 的 dev 划分两题：`marshmallow-code__marshmallow-1359` 与 `pydicom__pydicom-1256`。这些是开发样本，不代表中等难度认证或独立保留集。数据提交固定为 `b0dde1093fe417d83b7184254edf8199c1f0dff5`，另记录原始 Parquet 散列、仓库 base_commit、镜像 ID 与仓库摘要。镜像通过本项目指定代理下载，不修改全局 Docker 设置。

```powershell
.venv\Scripts\python -m pip install -e ".[evaluation,swebench]"
docker build -f scripts/docker/swebench-harness.Dockerfile --build-arg BASE_IMAGE=docker.1ms.run/swebench/sweb.eval.x86_64.marshmallow-code_1776_marshmallow-1359@sha256:440807ded8d239ea71daaf31d3158013e58b9cdfad8a56d4f82e646426d3f4e6 -t mewcode-swebench-harness:5.0.2 scripts/docker
.venv\Scripts\python scripts/prepare_swebench.py --endpoint https://hf-mirror.com --image-prefix docker.1ms.run
.venv\Scripts\python scripts/validate_swebench.py
```

评分镜像固定官方 `swebench==5.0.2`，并从固定摘要的官方 Docker `29.2.1-cli` 镜像复制客户端。评分时连接本机 Docker 服务，不另启服务，也不修改全局配置；任务镜像和评分镜像的实际 ID 随题目冻结。数据已装配时，先归档旧目录再重新准备，不能覆盖已冻结版本。

装配后位于 `.mewcode/evaluation/datasets/swebench-lite/`。`manifest.json` 仅含公开题面与复现元数据，`grading/` 保存官方参考补丁、测试补丁和测试清单。创建批次时单独复制评分资产；不将它们写入公开题目、源码快照或 Agent 容器。

运行结束后导出 `model.patch`，官方 `swebench==5.0.2` 在独立 Linux 评分容器中运行。主要结果为官方 resolved，最终答复是否完成另行记录；即使最终答复中断，已有的有效官方成绩仍保留。报告缺失、测试没有实际运行、已识别的环境故障均为无法判定，不能作为 Agent 修复失败。每次评分使用新 run_id，避免复用官方旧补丁缓存。

**本地评分验收通过，首批真实基线已完成。** 四次评分器校验保存于 `checks/swebench-linux-243bb3029d/`，均正常完成测试与容器清理，脚本确认为 LF：

| 题目 | 官方参考补丁 | 空补丁 | 每次官方检查数 |
| --- | --- | --- | --- |
| `marshmallow-code__marshmallow-1359` | resolved=true | resolved=false | 77 |
| `pydicom__pydicom-1256` | resolved=true | resolved=false | 23 |

这些对照验证评分器能区分修复与未修复，不代表模型已解决两题。Windows CRLF 的旧校验保留在 `checks/swebench-calibration-bfad6678/`；缺少 Docker 客户端的旧校验保留在 `checks/swebench-linux-8b179cbb65/`，均为无效校验。校验材料不进入学习队列；创建真实计划时校验结果还必须与所选题目的修订一致。

任务集页面展示装配的两题、公开来源与本地校验状态；页面读取不访问数据集网络，也不调用模型。真实任务通过冻结计划显式启动。

本地接入验收中，项目全量回归 1041 项通过；摘要复制修复后接入回归 23 项通过，其中新增两项检查确认本轮通过或未通过均不改写上一轮摘要。现有摘要的历史部分已根据原档恢复，46 个本轮原始评分及日志文件内容未变，修复记录位于 `checks/swebench-summary-repair-922fb563/repair.json`。原有 3 个批次、24 次运行、24 份评价、40 条额度请求记录和 736 个产物散列未变；页面与 390 像素窄屏检查通过。该验收阶段的远程模型请求增量为零。

### 首批真实基线：2026 年 11 月 10 日

批次 `batch-bedd738493f64bc0` 使用 `gpt-6-luna`，两题各一次，无 Skill；每题上限 15 次请求，全批 30 次，输出上限 3072，不自动重跑。

| 题目 | 官方解决结果 | 官方检查 | 最终交付 | 实际请求 |
| --- | --- | --- | --- | --- |
| `marshmallow-code__marshmallow-1359` | 已解决 | 77/77 通过 | 未完成，达到请求上限 | 15 |
| `pydicom__pydicom-1256` | 已解决 | 23/23 通过 | 已完成 | 9 |

共 24 次请求，问题解决 2/2、完整交付 1/2。总量 866188 token，其中输入缓存命中 761795，费用未知。首题因达到迭代上限，批次显示已中断；有效官方成绩仍为通过。两道开发样本的单次运行不代表完整数据集成绩，也不能证明 Skill 或自进化收益。

首题的文件写入将 LF 转为 CRLF，使补丁约 302 KB；忽略行尾后实际只替换 1 行源码、增加 16 行测试。新增测试在最后一次断言修改后未再次执行，官方通过也不能替代这一步验证。该现象已保留在原轨迹中，基线批次未修改执行器或重跑追分。

报告与机器可读结果位于 `batches/batch-bedd738493f64bc0/findings.md`、`small-evaluation-summary.json`。两条轨迹已同步并从 Opik 读回，两项学习任务处于待分析；页面验证了解决结果与交付状态、完整调用及窄屏展示。原有记录和 736 个产物散列未变。

后续已修复 `edit_file` 和 `write_file` 的换行保留：编辑及覆盖已有文件沿用原 LF／CRLF，新文件保留传入格式。49 项相关回归及 1054 项全量测试通过；本地 Git 验证中，1693 行文件只改单行时均为 1 行增加、1 行删除，未编辑行及换行保持不变。记录见 `checks/file-newlines-local.json`；本次修复未调用模型或重跑官方评分，历史成绩保持原样。

## 实际验证

### 评测基座：2026 年 11 月 9 日

未新增付费模型调用：

- 全量项目测试：`pytest tests --ignore=tests/fixtures -q`，998 项通过。fixtures 中的样例测试由独立评测工作区执行，不能直接作为主项目测试收集。
- 固定响应演示：`batch-9b124e3783bd4239`，修复与诊断各一道、两组，共四次任务，20 次本地固定响应；两次修复通过、两次诊断待复核。
- 已验证后台执行使用冻结源码，工具参数、退出码、完整响应块与证据均已落盘；共享预算、停止恢复标记和零额度由测试覆盖；另实际启动并停止独立执行进程，确认全部十项计划标为中断，未新增远程请求。
- Opik 同步与读回：演示批次四条根轨迹、两组各两条实验项；分页可以读全，重复同步不增加实验项或求解请求，待审没有 solved 数值分。
- 历史真实批次：八题十六次运行，7 次通过、1 次未通过、8 次待复核；128 次历史请求。16 条根轨迹和两组各 8 条实验项已读回，604 个已登记产物的内容散列与导入时一致。
- 浏览器检查：五个主页面、全部运行详情页签、完整请求查看、390 像素窄屏；未发现页面脚本错误或横向溢出。

验证材料位于 `.mewcode/evaluation/checks/`；固定响应演示和历史真实成绩明确分开。

### 学习队列：2026 年 11 月 10 日

- 使用原验收命令 `pytest tests --ignore=tests/fixtures -q`，全量项目回归 1020 项通过；学习队列包含 20 项检查，评测与队列相关回归共 38 项通过。复查新增的 5 项检查先复现失败，再验证修复，覆盖失效队首继续领取、重开任务时间清理、重启补漏、来源族一致性和本项目演示清单重导入。
- 浏览器验证了任务筛选、调度详情、原运行跳转和用途变更后的读回；390 像素窄屏无页面溢出，未发现脚本错误。用途变更在临时测试数据上执行。
- 已同步当前三个批次，共 24 条学习任务：16 条历史真实运行因用途仍为 unassigned 跳过，8 条固定响应运行因演示属性跳过。没有将其开放给学习器或生成经验。
- 同步前后批次、运行、评价和请求记录一致；604 个历史产物的散列与原登记值一致。真实模型请求增量为零。
- 额外使用 `python -X utf8` 运行时，既有 Hook 中文标准错误解码测试失败，独立复现为父进程 UTF-8 与子进程本地编码不一致；原验收命令下该项及全量均通过。本次未修改 Hook 模块，不将正常模式通过表述为已解决此兼容问题。

验证记录为 `checks/learning-queue.json`、`checks/learning-ui.json`，同目录保存桌面与窄屏截图。

## 下一阶段

当前已具备自进化所需的评测输入与反馈入口，SWE-bench Lite 已通过小样本评分验收并取得首批真实无 Skill 基线。文件换行问题已完成本地修复，学习分析器已完成本地与两题真实接线验收；尚无通过引用校验的经验候选，下一步应先改善材料可用性及提炼质量，再接入经验整理与 Skill 资源生成。尚未实现经验合并、Skill 资源生成与采用、多机调度或 fork 子 Agent 评测；候选收益仍需独立保留任务验证。反复提高同一个开发集分数只能证明对该开发集的适应。
