# 长任务代码评测

这套评测回答三个问题。模型能否在同一个仓库连续接三次需求、在后续功能加入时保住旧行为，并在约定的调用预算里交付。另用两道 Django 问题和[三道标称工时超过四小时的公开仓库任务](verified-long.md)检验大仓库定位和实际回归。

模型版本、预算、初始行为、失败记录和实测结论见[长任务实测记录](long-horizon-results.md)。

## 版本和可比性

`horizon-3` 只在展示公开用例的 Python 异常栈时把容器的随机临时目录规整为 `./`。例如同一份 `parser.py` 的报错保留文件名、行号和异常信息。每个实际测试仍使用独立临时目录，项目输入、期望值、返回值、隐藏用例、运行上限及评分判断均不变。原版和候选版必须在同一协议内配对。只固定温度不能排除推理引擎或其他环境变化造成的差异。

使用 `freeze` 的 `--suite-revision` 为各运行时指定同一评测器。示例分别冻结原版和首次改版，使用同一第三版协议。

```powershell
python -m mewcode.evaluation.horizon.freeze 3c62457 .\original-h3 --suite-revision 2ab2076
python -m mewcode.evaluation.horizon.freeze 914accc .\previous-h3 --suite-revision 2ab2076
```

复查历史 `horizon-2` 时，换用该批次原先记录的评测器提交和全新目录，设置 `PYTHONPATH` 指向冻结目录后再调用对应复判入口。原版与首次改版 32K 队列沿用 `914accc` 的程序。不同协议摘要不参与胜负计算。

## 题目和隔离

| 分区 | 项目 | 三轮需求 | 最终检查 | 其中隐藏 |
| --- | --- | --- | ---: | ---: |
| 开发 | inventory | 库存预留、确认与取消、批量事务 | 17 | 10 |
| 开发 | telemetry | 事件更正、带锚点的分窗、补空窗 | 18 | 11 |
| 开发 | routes | 最低费用、禁行和步数限制、途经顺序 | 22 | 15 |
| 保留 | invoice | 优惠分摊、整数计税、部分退货 | 26 | 19 |
| 保留 | scheduler | 依赖调度、并发与优先级、失败重试 | 19 | 12 |
| 保留 | catalog | 跨租户版本决议、补丁回放、游标分页 | 25 | 18 |
| 保留 | notebook | 文档标题与围栏、锚点、跨页诊断 | 21 | 14 |
| 保留 | patchset | 精确替换、跨文件原子变更、撤销重做 | 24 | 17 |
| 迁移 | occupancy | 重叠预约去重、时间窗口裁剪、最早峰值 | 17 | 10 |
| 迁移 | podium | 同名累计、并列截取、撤销原始行 | 17 | 10 |

`transfer` 是独立迁移集，不改变原有开发集与保留集。先确定运行时，再加入两道题。命令行与项目定义增加分区选项后，评测器摘要也随之改变。迁移组对照双方都使用 `402b1ad` 的评测器，旧的八题对照继续使用 `2ab2076`。下面的命令使用本机模型配置与已经准备好的评分镜像。

```powershell
python -m mewcode.evaluation.horizon.runner calibrate --split transfer --image $image --output "$run/cal-transfer"
python -m mewcode.evaluation.horizon.runner run --config $cfg --split transfer --image $image --max-calls 72 --stage-calls 12 --max-tokens 2304 --timeout 900 --output "$run/transfer"
python -m mewcode.evaluation.horizon.report "$run/transfer" --regrade
```

这些是原创的 Python 小仓库，每个包含 3 至 7 个源码文件。每轮仅给出当前需求和之前的合同。新建对话，复用该题的真实文件状态和临时学习目录，不回滚前一轮失败。题目之间、对照组之间的源码和个人档案均隔离。开发集可以用于诊断，保留集用于冻结后的配对。读取保留集结果后再改框架，同题复跑只能算回归。

每题的初始代码、参考实现、分阶段说明和检查都有同一个版本摘要。所有题目在运行前要求初始代码通过旧行为、每轮至少一个隐藏检查失败、参考实现全部通过。`tests/test_horizon_quality.py` 还在每题的参考实现里引入一个边界错误，验证公开检查全过时隐藏检查仍会失败。

- 真实 `AgentLoop`、工具注册、权限决策、协同和学习参与作答。只开放题目文件和 `check`。测试程序不在模型的工作目录。`check` 只返回已公开的例子和错误，模型不能改变验收条件。
- 评分走本地 Linux Docker，固定镜像 ID，禁止拉取、联网和挂载宿主目录。进程是非 root，根文件系统只读。每个输入使用独立子目录和新解释器。仅将源码与输入送入容器，在外部比较 JSON，`true` 与 `1` 分开。超时、错误返回、非有限数字和超限输出算该例失败。
- 隐藏用例只在评分端使用。公开仓库里的题库对开发者可见，这种隔离只能防止评测期间的直接读取，无法证明模型从未接触过类似任务。容器负责限制正常评测的执行范围，面对蓄意对抗的代码仍应使用专用隔离主机。
- 不加载工作区里的用户项目、个人笔记、私有技能或任意命令。原始归档含任务补丁、工具结果和临时路径，对外分享前应核对。建议优先分享比较器生成的统计文件。

## 评分与报告

首先看完整交付的项目数，再看按时交付轮数、最终的隐藏项和总检查数。单题胜负也用这个顺序逐项比较。最后一轮修复了前两轮的缺陷可以改善最终分，但无法补回已经错过的按时交付。

| 字段 | 含义 |
| --- | --- |
| `completed` | 三轮循环都正常结束，不代表测试通过 |
| `delivered_stages` | 本轮正常结束且该轮全部检查通过的次数 |
| `checks_passed` | 最后一份代码通过所有累计检查 |
| `accepted` | 三轮都按时交付，环境故障为 `null` |
| `hidden / hidden_total` | 最终快照隐藏检查通过数和总数，每例只计一次 |
| `stage_hidden / stage_hidden_total` | 各轮累计隐藏验收，含前序回归，不作为独立样本 |
| `gained / lost` | 最终快照相对对照组新增通过或退化的检查 |
| `retained / previous_passed` | 上轮通过的检查中，本轮依旧通过的数量及分母。各项目单独从第一轮开始累计 |
| `regressions` | 上轮已过、本轮失败的次数。上轮失败项不进入分母 |
| `attempts` | 两组实际模型请求次数，含不可用样本、调查、复核和重试 |

总预算和每轮预算共享同一计数器，并发前先预占。`--connect-retries` 只允许连接尚未建立的错误重试，默认零次，最多两次。读写中断、HTTP 错误与缺少结束标识的流不重放。请求预算耗尽、输出截断或超时仍对留下的文件判分。环境不可用时停止该批，配对报告排除双方对应题并给出原因，缺题或版本不一致的批次拒绝比较。各模型的输入和输出令牌只按已回传的用量累加，不按推测的单价计算费用。

## 复测原创任务

使用 Python 3.11 以上、Git 和可运行 Linux 容器的 Docker。准备本地 Python 3.12 镜像，镜像标签可以替换为已有镜像 ID。下面是 PowerShell 命令，假设在项目根目录运行。

```powershell
python -m pip install -e ".[dev]"
$image = "python:3.12-slim-bookworm"
docker pull $image
$run = Join-Path ([IO.Path]::GetTempPath()) ("mew-horizon-" + [guid]::NewGuid())
New-Item -Type Directory -Path $run
$cfg = Join-Path $run "local.yaml"
@"
protocol: openai
model: Qwen3-4B-Instruct-2507-Q4_K_M
base_url: http://127.0.0.1:18526/v1
api_key: local
"@ | Set-Content -LiteralPath $cfg -Encoding utf8
python -m mewcode.evaluation.horizon.runner calibrate --split dev --image $image --output "$run/cal-dev"
python -m mewcode.evaluation.horizon.runner calibrate --split holdout --image $image --output "$run/cal-holdout"
$env:MEW_TEST_HORIZON_IMAGE = $image
python -m pytest -q tests/test_horizon.py tests/test_horizon_report.py tests/test_horizon_quality.py
```

本地推理需提前启动兼容 Chat Completions 和工具调用的模型服务。实验使用 [Qwen3-4B-Instruct-2507 的 GGUF 量化版](https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF)。权重文件 SHA-256 为 `3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597`。对应的 llama.cpp 参数如下。

```powershell
llama-server -m Qwen3-4B-Instruct-2507-Q4_K_M.gguf -a Qwen3-4B-Instruct-2507-Q4_K_M --host 127.0.0.1 --port 18526 --jinja --reasoning off --no-webui -ngl 0 --fit off -c 24576 -np 1 --cache-ram 192 -ctk q8_0 -ctv q8_0 -fa on -t 6 --seed 42 --log-disable
```

将旧实现与当前评测器放到独立的 `PYTHONPATH` 目录。命令只读取已信任的 Git 提交，不切换分支。不同批次输出目录必须是新的。每次都用同一解释器，避免旧版启动脚本导入其他目录。以下示例是保留集，共五个项目，每组上限 180 次。开发集改用 `--split dev --max-calls 108`。可用重复的 `--case` 指定子集。

```powershell
python -m mewcode.evaluation.horizon.freeze 3c62457 "$run/control"
python -m mewcode.evaluation.horizon.freeze HEAD "$run/candidate"
$previous = $env:PYTHONPATH
try {
    foreach ($variant in "control", "candidate") {
        $env:PYTHONPATH = Join-Path $run $variant
        python -m mewcode.evaluation.horizon.runner run --config $cfg --split holdout --group auto --image $image --stage-calls 12 --max-calls 180 --max-tokens 2304 --worker-rounds 1 --timeout 900 --output "$run/result-$variant"
        if ($LASTEXITCODE -gt 1) { throw "环境异常，检查归档" }
    }
} finally { $env:PYTHONPATH = $previous }
mewcode-horizon-report "$run/result-control" --compare "$run/result-candidate" --html "$run/report.html"
mewcode-horizon-report "$run/result-control" --regrade
mewcode-horizon-report "$run/result-candidate" --regrade
```

默认拒绝外部地址。确实允许付费模型时，单独指定已有的 HTTPS 配置和 `--allow-remote`。本轮网关配对使用 `--split holdout --case invoice --stage-calls 12 --max-calls 36 --max-tokens 3000 --connect-retries 2`。保留相同的任务、镜像、模型和上限。`--group solo` 同时关闭自动协同、进度提示和自适应学习，用于整体功能开关对照。单独衡量委派的效果时，用同一版本及同一端点类型的自动组生成 `lead` 对照。输入模型、每题预算、学习、进度提示和可信验收保持一致，主任务独自处理全部工作。这个对照必须在同一运行时代码下进行，读取已有批次的实验条件，不把作答、补丁或分数发给模型。

```powershell
python -m mewcode.evaluation.horizon.lead "$run/result-candidate" --config $cfg --max-calls 180 --output "$run/lead"
mewcode-horizon-report "$run/lead" --compare "$run/result-candidate" --html "$run/delegation.html"
```

下文的八轮偏好、检索追问和 FRAMES 也都默认使用回环模型。新版在单次命令里明确添加 `--allow-remote`，并指定 HTTPS 配置时，才允许使用网关。不会在本机模型慢或出错时自动转发。本机与远程归档分开标识。远程迭代会把对应题目、临时仓库片段、模拟资料或公开检索证据发往所选模型端点，可能产生费用。检索与 FRAMES 的远程评测另存 `model-calls.json`，发送前登记序号，失败保留状态，不记录请求正文和访问凭证。历史版本的复测开关以对应版本的 `--help` 为准。

同条件的原创题若分开运行，在 `study.json` 里将同一组 `coding` 的 `before` 和 `after` 写成一一对应的目录名数组。每个目录独立校验，原有请求号和单阶段预算保持不变。只有每对题目一致、各臂的运行时和分组分别相同、各批模型与评分条件相同、预算严格按每题三轮均分时才汇总。不同对之间不能重复题目。同一个对照批次可能被多次引用，计算全局用量时应按原始批次去重。

若要按历史评测器重跑，在 `freeze` 命令后附加 `--suite-revision <可信提交>`。运行时与评测器会从两个提交分别提取。原 Django 配对使用 `--suite-revision 0195e95`，扩展仓库用后续版本。

运行命令退出码 0 表示全通过，1 表示有未通过任务，2 表示参数或环境不可用。比较命令 0 表示比较成立，和胜负无关。可选的 `--html` 生成离线报告，点击项目可以展开三轮结果和退化清单。页面无需脚本和外部服务。每个批次的 `manifest.json`、`results.json`、各阶段文件、补丁及轨迹都可复查。`mewcode-eval --import <批次目录>` 可将结果导入[评测控制台](evaluation.md)。离线复判会重新跑所有快照，仅对比检查结果，不请求模型。

## 整批复判

解压实验资料后，可以一次校验整组实验，不需要模型密钥。只对可信来源的本地归档操作，确认 Docker 中已有各批次记录的固定镜像。仅需提供清单涉及的数据源。若只有原创题，省略下面的 `--data`、`--long-data`、`--frames-data`。真实仓库的准备方式见下文及[超四小时实例](verified-long.md)。

```powershell
python -m mewcode.evaluation.horizon.study .\results --output .\replayed --data .\django-data --long-data .\long-data --frames-data .\frames-test.tsv
```

`results/study.json` 里列出要比较的批次目录。下面列出四种常用类型，目录名可替换。另支持 `frames` 真实网页和 `examples` 公开题面示例，后者的配置见[真实长任务](verified-long.md#题面示例的独立复现)。`coding` 必须使用当前 H2 评测器，`verified` 根据任务选择相应数据目录。`continuity` 从两组会话文件重复判题和格式匹配。`research` 用归档内容检查引用和评分，不复现上游访问。一个批次可参与不同配对，原创代码快照在同次命令中只复判一次。系统按同镜像、同题目单独运行初始代码，核对实际变更清单，并逐题列出相对起始代码新增和丢失的通过项。实验组若只保住原有行为，仍可能在对照组写坏代码时胜出，不能视为完成需求。

```json
{
  "schema": 1,
  "trials": [
    {"kind":"coding","label":"保留集","before":"original","after":"experiment"},
    {"kind":"verified","label":"真实仓库","before":"old-repo","after":"new-repo"},
    {"kind":"continuity","label":"偏好学习","archive":"preferences"},
    {"kind":"research","label":"检索追问","archive":"web-dialogs"}
  ]
}
```

输出目录必须是新目录。`verification.json` 保存逐批次复判记录和差异，`report.html` 是无脚本、无需联网的对照页面。至少五组对照时，顶部按任务类型列出核心指标，点击任一组查看证据和细项。多个对照可以共享同一批次，不能把各行任务数或请求数相加。退出码 0 表示复判一致，1 表示有差异或未判分，2 表示归档或环境有误。复判一致不代表模型完成任务。源码与补丁可以重跑验收，模型内部过程、远端实际成本和墙钟耗时无法从快照还原。报告会核对原始的请求号、用量总数和分轮计时，单列缺少用量的请求。真实仓库还会列出有补丁的题数，便于识别只读调查后直接结束的情况。

## 跨会话技能和用户偏好

三轮需求结束时，技能可能才达到采纳门槛。为观察后续使用，另设八次独立的包裹计费修改。首轮设置本项目用表格汇报，第 3 轮临时改为段落，第 5 轮持久改为分点，第 7 轮忘记格式。第 2、4、6 轮不提醒风格，第 8 轮观察撤回后的提示。每次新建对话、保留项目和学习目录。任务简单且指定仅改一行，不参与三轮仓库能力总分。

```powershell
# 下面使用本机模型，两个隔离组，每组 8 轮，每轮最多 6 次模型请求
mewcode-continuity --config $cfg --image $image --output "$run/preferences" --max-calls 96
mewcode-continuity --regrade "$run/preferences"
```

两组在同一运行时中只切换 `adaptive_learning`。费率检查由 Docker 评分，首重公开、续重隐藏。`implicit_format` 分别检查第 2、4、6 轮实际最终答复的 Markdown 结构。`implicit_delivered` 同时要求对应代码通过当时的全部累计检查并按时交付。`skill_seen` 和 `preference_seen` 标记主任务请求中实际出现过经验或偏好的轮次。`isolated` 检查同一临时账号的另一个项目是否收到本项目的提示。当前测的是工作流经验与展示偏好，格式匹配不说明回复语义一定正确。离线复判重跑代码、重新识别已保存的最终答复格式，不重放模型推理或历史提示。

## 跨会话状态回放

参考 [LongMemEval](https://proceedings.iclr.cc/paper_files/paper/2025/hash/d813d324dbf0598bbdc9c8e79740ed01-Abstract-Conference.html) 的信息更新与应当不回答的场景，以及 [LoCoMo](https://aclanthology.org/2024.acl-long.747/) 的长程多会话思路。这里的六段经历和评分规则均为原创，不使用两者的原始数据或官方分数。探针覆盖明确偏好、隐含纠正、跨项目和用户隔离、一次性格式要求、场景切换、撤回、重新指定、技能启用与回退、人工否决和恢复。

使用 `d4469be` 中的 `retention.py` 固定事件和期望，校验摘要为 `570070a5e6ed7dc78f99c7f694c3ff1f11a16a0e98071d894c2f25c9ceae94ec`。每版共 181 个合成事件和检查点，使用两个临时用户目录和项目键，每步重新打开经验库。真实执行偏好提取、持久化、技能状态变更和后续提示读取。工具成功和失败记录来自脚本，未执行任何用户命令。仅测下一轮能否得到正确的提示与调度偏好，模型是否照做看上一节。运行时必须是可信版本。

```powershell
$memoryRun = Join-Path $run "retention"
New-Item -ItemType Directory -Path $memoryRun
python -m mewcode.evaluation.horizon.retention --output "$memoryRun/results.json"
python -m mewcode.evaluation.horizon.retention --regrade "$memoryRun/results.json"
```

输出包含各探针的预期与实际枚举值。复判只核对已保存的观察、汇总和版本。重做实验需切换对应运行时再执行 `--output`，可直接比较两份结果。整批清单支持 `{"kind":"retention","archive":"retention","label":"跨会话状态"}`。

## 多轮网页检索

[FRAMES](https://arxiv.org/abs/2409.12941) 将检索和跨资料推理放进同一任务。这里采用两个原创的四轮对话，分别涉及科学节和软件插件。前一问找到的场馆或插件是追问中的省略对象。检索索引只按真实收到的关键词返回固定的虚构网页，混入往届公告、文档版本、容易混淆的金额和网页内的干扰指令。模型只能看到问题、历史和后端实际提供的材料。

路径经过 FastAPI、临时 SQLite、历史读取、模型工具选择、SearXNG 适配、排序和引用核对。HTTP 层在进程内替换搜索索引，只将对话请求发往显式指定的模型。使用 `web` 可选依赖。它不测试真实互联网覆盖率、生产模型成本或网络时延。

```powershell
mewcode-research-trial --config $cfg --max-calls 32 --output "$run/web-dialogs"
mewcode-research-trial --regrade "$run/web-dialogs"
```

- 每轮最多 4 次模型请求，单次上限 300 输出令牌，温度 0，沿用服务本来的检索限制。持续使用同一会话 ID。每段最后检查原租户可见四轮记录，另一租户同名用户访问得到 404。
- `retrieved` 只计确实进入模型输入的目标来源。`supported` 要求同一句里有对应事实和当前轮正确出处。对比题要求两句各有独立引用。`passed` 还要排除旧数据、捏造链接和干扰指令。不足以作答的两问须检索相应对象，确实拿到相关资料，并明确不作无依据的数字推断。单纯返回空搜索或通用失败信息不得分。
- `followups` 给出首问以外通过的轮数，共 6 轮。`complete` 是四轮全部通过的会话数。脚本化模型只用于校准，`tests/test_horizon_research.py` 还包含错配出处、金额反置、否定陈述及篡改结果的反例。评分为针对这组问题的保守规则，可能漏掉正确的同义表达。归档只保存虚构场景的答案、检索词、编号、出处和统计，复判重新核对这些记录，不回放模型。

## FRAMES 公开网页多跳子集

以 [Google FRAMES 原始数据](https://huggingface.co/datasets/google/frames-benchmark)和[论文](https://arxiv.org/abs/2409.12941)为来源。从固定版本挑选英文短实体问题，各标注两个不同的英文维基词条。选择过程不使用模型分数。只取 60 到 275 字符、答案含 1 至 4 个英文词且至少 5 字符、首字母大写、题干不直接包含答案的题，排除空答案、否定和未知等项，过滤带查询串或片段的链接。符合本次筛选的 63 道题按字符串 `mew-frames-v1|` 加题号的 SHA-256 升序排列。首四道 493、818、672、569 用于开发，接着四道 167、670、709、693 用于保留。程序固定了题号和整份 TSV 摘要。

首次比较开发组和保留组后，在 `cb7697d` 追加了独立盲测。`blind_order` 先排除已有八题，再对短英文答案、链接和题长重新做显式格式校验。57 个合格题号以 `mew-frames-blind-1|` 加题号的 SHA-256 升序排列，取 320、488、568、814。两个筛选器的正则和排除词表有差别，不能按原先的 63 减 8 计算。本批次冻结题号后仅检查汇总表现，未将保留问题或参考答案用于改写提示。再次使用同组时应视为回归。

```powershell
$frames = Join-Path $run 'frames-test.tsv'
Invoke-WebRequest -Uri 'https://huggingface.co/datasets/google/frames-benchmark/resolve/01448f9500f3a1d19d442c74b5c0f18b63bc7abc/test.tsv' -OutFile $frames
# 每批 4 题，下面使用本机模型。检索关键词通过 HTTPS 发给英文维基。
mewcode-frames --data $frames --split dev --config $cfg --max-calls 16 --output "$run/frames-dev"
mewcode-frames --data $frames --split holdout --config $cfg --max-calls 16 --output "$run/frames-holdout"
mewcode-frames --data $frames --split blind --config $cfg --max-calls 16 --output "$run/frames-blind"
mewcode-frames --data $frames --regrade "$run/frames-dev"
```

每道题独立发给 `/v1/chat` 临时会话，不提供答案、词条标题和地址。问题后只加统一的简短作答及引用要求。使用真实后端和 SQLite，限定英文维基、最多两轮搜索、单轮最多返回八条、每题合计不超过 12 次搜索与提取。最多四次模型请求，每次至多生成 300 个令牌，温度 0。连接故障仍计请求，所有检索都不可用的题单列，保留在端到端总分母里。模型服务中断的批次停止并标明不可判。

- 短答案匹配会忽略正文中的引用、首尾常见标点、大小写和多余空白。额外解释、别名或另一种写法可能导致失分。
- 参考页召回按实际送给模型的词条计算。参考页被引用还要核对正文编号、服务返回的 URL 和送达模型的地址。两个指标均按题内去重，不跨题合并。
- 严格通过要求短答案匹配，且两篇标注文章均被引用。没有用大模型裁判，无法证明所有推理过程成立。其他可靠网页、词条重定向和同义名称可能不被认可。此分数与官方 FRAMES 全量分数不可比较。
- 整批复判可在清单中加入 `{"kind":"frames","archive":"frames-dev","label":"公开百科开发集"}`，并给 `study` 传入 `--frames-data $frames`。复判仅读取存档和 TSV，不再次访问网页。实网结果会随时间变化。

## 两道公开真实仓库任务

从 [SWE-bench Verified](https://huggingface.co/datasets/princeton-nlp/SWE-bench_Verified) 固定修订 `c104f840cc67f8b6eec6f759ebc8b2693d585d4a` 选择两道标注为 1–4 小时的任务。该标注来自数据集，不能用来推算智能体的工作时长。

| 任务 | 代码版本 | 目标失败 | 既有回归 |
| --- | --- | ---: | ---: |
| `django__django-15268`，迁移操作合并 | [0ab58c1](https://github.com/django/django/tree/0ab58c120939093fea90822f376e1866fc714d1f) | 3 | 130 |
| `django__django-16560`，约束验证的错误码 | [51c9bb7](https://github.com/django/django/tree/51c9bb7cd16081133af4f0ab6d06572660309730) | 8 | 66 |

`prepare` 显式下载数据集、两份 Django GitHub 快照和四个纯 Python wheel。每份材料写入前校验固定摘要，已有文件不匹配时停止。命令需要约 23 MB 网络流量。DuckDB 仅用于准备数据，运行评测不需要它。

```powershell
uv run --with duckdb==1.4.4 python -m mewcode.evaluation.verified.prepare "$run/data"
mewcode-verified calibrate --data "$run/data" --image $image --output "$run/django-calibration"
$env:MEW_TEST_SWE_DATA = Join-Path $run "data"
python -m pytest -q tests/test_verified.py
mewcode-verified run --data "$run/data" --config $cfg --max-calls 48 --task-calls 24 --timeout 2400 --context-window 24576 --worker-rounds 2 --image $image --output "$run/django"
mewcode-verified-replay "$run/django" --data "$run/data"
```

最初的可见检查运行整个原测试模块。第一题有三项旧断言与新契约冲突，会导致参考补丁通过正式测试却被拦在交付前。`a0aaa7a` 起的 Django 第二版只在未修改的原测试中选择需保留的方法，同名方法全部保留。两道题的公开回归分别有 137、66 项，初始代码和参考实现均须通过。数据集新增的目标测试仍只参与提交后的正式评分。旧版归档仍可复判，两种公开检查协议不可直接配对。首判与复判不一致时，`differences` 保存差异供复查。

使用上面的 `PYTHONPATH` 切换方法可以分别运行两个版本。每个任务从独立目录开始，默认使用本机模型。远程开关、公开片段范围与重试预算见[真实仓库约束](verified-long.md#准备和复测)。工作区提供原始 Python、文本及配置文件，允许修改 `django/` 内的已有 Python 文件。模型看到原始问题和相关模块的原测试反馈，看不到参考修复、提示、测试补丁和评分清单。测试阶段在独立容器重建 Git 快照、叠加提交和数据集测试补丁。用 SQLite 运行对应模块，核对每个 `FAIL_TO_PASS` 和 `PASS_TO_PASS` 名称。未执行或跳过不算通过。额外记录进程退出码、是否正常交付、`model.patch` 和 `predictions.jsonl`。

复判只需原归档、已校验数据和同一镜像，无需模型或网关密钥。对比两个批次时加 `--compare "$run/django-new"`。它会核对预算、任务版本、请求序号、测试环境和预测文件，按行校验原文并在内存重建补丁，再独立执行测试。`identical` 表示复判分数与归档相符，`resolved` 看修复和回归，`accepted` 还要求模型在预算内正常交付。缺题、不可用记录或混用评测条件会报错。

本地 Python 3.12、SQLite 和所选测试模块与[官方 SWE-bench 全量评测流程](https://www.swebench.com/SWE-bench/guides/evaluation/)存在区别。这里的数字只能描述这两道题和本地环境，禁止合并进原创题的通过率。若在官方环境运行，可直接使用 `predictions.jsonl` 重新判分。

## 设计参考

参考 [SWE-Bench Pro](https://proceedings.mlr.press/v306/deng26f.html) 的跨文件长程任务、[FeatureBench](https://github.com/EnvCommons/FeatureBench) 的完整功能交付和 [Terminal-Bench 4.1](https://www.tbench.ai/news/terminal-bench-4-1) 的隔离验证思路。原创任务没有使用这些项目的官方评分。[METR 时间跨度研究](https://metr.org/time-horizons/)要求独立的人类耗时标定，三轮交付不能换算为对应的人类小时数。


## 跨站连续联网验收

在一套独立的[网页后端](web-assistant.md)安装 `web` 依赖并启用通用联网索引与模型。为验收进程设置 `MEW_WEB_BASE_URL` 和专用账号的 `MEW_WEB_USER_TOKEN`。这项检查会在后端保存三段真实对话，并会产生搜索和模型请求。请使用独立测试库，避免在日常账号里产生测试记录。

```powershell
python -m mewcode.evaluation.horizon.web_history --output web-history.json
```

三段会话各有三轮。先分别检索两个公开事件，再按时间合并，每件事各写一句且重新引用。每轮发出 `search=required`、`depth=deep` 和对应的官方域名，最多保留六条结果。客户端不会发送目标年份、具体网址、上一轮回答或参考摘录。会话 ID 只允许在同一组中复用。与原来的 `check_pages` 题目和固定材料重放分开统计。这个协议已提供域名，不能衡量模型自己识别权威域名的能力。

| 主题 | 事件和来源 | 事件和来源 |
| --- | --- | --- |
| Web | [CERN 记载万维网发明于 1989 年](https://home.cern/science/computing/the-birth-of-the-web/short-history-web) | [W3C 记载联盟创立于 1994 年](https://www.w3.org/about/history/) |
| 望远镜 | [欧洲航天局记录韦伯于 2021 年发射](https://www.esa.int/missions/about-us/directorates/science/webb/webb) | [NASA 记录哈勃于 1990 年发射](https://science.nasa.gov/mission/hubble/observatory/missions-to-hubble/deployment/) |
| 博物馆 | [上海博物馆创建于 1952 年](https://www.shanghaimuseum.net/mu/frontend/pg/infomation/about) | [国立历史博物馆筹备处于 1912 年成立](https://www.chnmuseum.cn/Portals/0/web/zt/100n/gbjx.html) |

每轮需要实际检索次数、时间和有证据的状态。回答只应包含所问年份。主体、事件、年份和来源编号要落在同一句中，引用的主机名需与实际链接及指定域名匹配，年份须在摘要中出现，标题和对应摘录共同支持事件。合并时还要逐项校验顺序。未通过与实际取证失败应单独看待。规则可能漏掉同义词、代词或额外背景，也不能判断所有语义矛盾。

连接或会话异常时保留已完成的轮次，在同一会话内跳过剩余问题，分母仍为九。记录已知请求数、用量未知轮次、判定和回答摘要哈希，不写入会话 ID、答案原文、凭证和整页内容。全部达标才返回零。


## 不限域的八道官网事实题

这组题独立于检索开发时使用的六个网页。先登记自然问句、目标发布方、答案值与匹配规则。复测时禁用正文补读清单，不向模型传入参考答案、评分规则或域名列表。分别发送八次临时请求，每次最多六条候选，允许最多十二次上游调用。在真实网络上执行，可能触发检索和模型计费。

```powershell
python -m mewcode.evaluation.horizon.open_web --output .\open-web.json
```

使用专门的测试账号，通过 `MEW_WEB_BASE_URL` 和 `MEW_WEB_USER_TOKEN` 连接后端。为区分缺资料和有资料却没用，脚本请求 `include_model_evidence=true`，与临时会话一起使用。输出只包含状态、时间、计数、题号和命中标志。

| 题号（从 0 开始） | 要核对的事实 | 参考页 |
| --- | --- | --- |
| 0 | 窗口函数首次支持的版本 | [SQLite 窗口函数文档](https://www2.sqlite.org/windowfunctions.html) |
| 1 | 万国邮政联盟成立年份 | [万国邮政联盟简介](https://www.upu.int/en/universal-postal-union) |
| 2 | 自由女神像地面至火炬顶端的高度，取整至英尺 | [美国国家公园管理局尺寸表](https://home.nps.gov/stli/learn/historyculture/statue-statistics.htm) |
| 3 | 首次引入泛型的版本 | [Go 发布公告](https://go.dev/blog/go1.18) |
| 4 | 清政府批准筹建京师图书馆的年份 | [中国国家图书馆历史沿革](https://www.nlc.cn/web/dsb_footer/gygt/lsyg/index_1.shtml) |
| 5 | 香港中文大学正式成立年份 | [香港中文大学创校历史](https://www.lib.cuhk.edu.hk/tc/libraries/ugallery/zonea/founding/) |
| 6 | 港珠澳大桥全长，单位为公里 | [港珠澳大桥香港工程项目](https://www.hzmb.gov.hk/) |
| 7 | 孙中山创办中山大学的年份 | [中山大学简介](https://www.sysu.edu.cn/xxg/zdjj1.htm) |

允许同一发布域名下其他页面。响应必须包含搜索时间、成功或部分成功的搜索状态、非零的检索和模型调用次数。要求模型收到的官网材料同时包含指定对象与事实值，数字必须在摘录中。回答值须和引用同句出现，且所引证据要和送入模型的证据一致。请求失败也计入分母，用量未知单列。日期、计量单位和词句以固定模式检查，可能漏掉同义表述，也无法排除碰巧出现相同数字或其他语义错误。此项衡量引用和值的对应关系，不能替代逐项人工核实。


## 首轮分工是否合适

新增的 `ambiguous` 组有 12 题，均需要模型判断。一半包含能独立调查的两个目标，另一半是单一故障加汇报、解释或依赖前一步的操作。此组用于诊断调度策略，作为单独一组报告。原来的两组题目未改变。

`d3e8f00` 固定了 20 道开发题与 12 道保留题。每组一半适合并行调查，一半先由主任务处理。题目覆盖中英文审查、单行修改、共享入口、串行条件、禁止读取、等待确认、用户独做偏好、明确要求协同和剩余请求不足。小型工程在临时目录生成，不访问实际业务项目。

```powershell
python -m mewcode.evaluation.horizon.routing --config .\local.yaml --split dev --output .\dispatch-dev.json
python -m mewcode.evaluation.horizon.routing --config .\local.yaml --split holdout --output .\dispatch-holdout.json
python -m mewcode.evaluation.horizon.routing --config .\local.yaml --split ambiguous --output .\dispatch-ambiguous.json
python -m mewcode.evaluation.horizon.routing --regrade .\dispatch-holdout.json
```

每题运行真实的 `Collaboration.plan`。只有进入规划分支才调用一次本机模型，模型不获得工具，最多生成 192 个令牌。其余决策由范围、权限、预算与依赖规则完成。只读预检可以读取临时文件。用最终首轮分工决定计分，另外核对禁止委派标记、不可读情形与规划请求中断。没有启动调查者或运行题目里的工作。请求计数只包含实际规划请求。复判从已归档的决策和题目重新计算各项分数，不请求模型。

这里的适合分工是预先设定的工程偏好。每项任务可能有其他有效的分工方式。这组评测只核对是否启动调查，不能说明是否节省时间或改善代码质量。实际交付效果另见[长任务对照](long-horizon-results.md#五道保留题与同版单智能体)。
