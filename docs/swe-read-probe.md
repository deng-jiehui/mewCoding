# SWE-bench Lite 首次文件选择诊断

目标是检查模型能否从公开问题和仓库原始版本选择值得先读的文件。仅记录选择和只读访问，不应用补丁、不执行仓库代码、不打正式修复分。当前环境缺少 Docker 及其套接字，未启用外部付费执行。按[官方评分指南](https://www.swebench.com/SWE-bench/guides/evaluation/)运行修复测试仍需要合适的隔离执行环境。

## 冻结方案

使用 [SWE-bench Lite 固定版本](https://huggingface.co/datasets/SWE-bench/SWE-bench_Lite/tree/b0dde1093fe417d83b7184254edf8199c1f0dff5)的 dev 分区。脚本核对 parquet 的 SHA-256，再按 base_commit 读取 GitHub 归档。指定 8 道题，对照组按是否在此前本地编辑实验中出现分开报告。每个实例都保留在分母中。没有读 test 分区，开发题不进入训练。

| 组别 | 实例 ID | 原始版本前缀 |
| --- | --- | --- |
| 新仓库 | pvlib__pvlib-python-1072 | 04a523faf |
| 新仓库 | pylint-dev__astroid-1196 | 39c2a9805 |
| 新仓库 | pyvista__pyvista-4315 | db6ee8dd4 |
| 新仓库 | sqlfluff__sqlfluff-1517 | 304a19782 |
| 旧题 | marshmallow-code__marshmallow-1359 | b40a0f4e3 |
| 旧题 | pydicom__pydicom-1139 | b9fb05c17 |
| 旧题 | pydicom__pydicom-1256 | 49a3da4a3 |
| 旧题 | pydicom__pydicom-1694 | f8cf45b6c |

准备进程只读取实例 ID、问题和起始提交。归档在内存中解析，跳过链接和大于 512 KiB 的 Python 文件，不解压到工作区。BM25 根据完整问题、路径与源码排序，k1 为 1.2，b 为 0.75，查询词去重。保留前 8 个候选，单独报告第一名命中和前 8 名中存在命中项的比例。

原模型和第 8 轮各运行两个条件。paths 仅给候选相对路径，lines 在相同位置再附一行匹配源码，按问题词的逆文档频率之和选取。问题最多展示前 640 token，候选证据每行最多 48 token。固定 CPU FP32、种子 42、贪心、批量 4、上下文 2048、单次生成上限 96 token。模型只能输出一次 read_file 调用，只传候选路径。格式错误、非候选路径和截断均计未命中。

保存四组预测后，独立评分进程复核数据和归档哈希，在虚拟源码树读取所选文件的前 4096 个字符并记录摘要。评分只解析参考改动中的原文件名，所选路径与任一改动路径一致即为命中。未按参考路径预定位，也未据此删题。合法但不同的定位方式可能被漏计，命中也不能证明解决了问题。

[CodeScout 原文](https://arxiv.org/abs/2603.17829)于 2026-03-18 公开，[官方实现](https://github.com/OpenHands/codescout)通过终端导航，比较文件、类和函数定位结果。这里缩小到第一步文件选择。[SemNav 原文](https://arxiv.org/abs/2609.31176)于 2026-09-25 公开，使用确定性检索提供候选，再利用代码证据调整判断。本次仅比较增加一行来源明确的证据是否改善选择，不引入语义图或额外模型调用。

## 本地复现

归档命名为完整提交 SHA 加 .tgz。准备和预测阶段不传参考补丁。评分进程单独读取同一固定数据文件。模型、归档、预测及评分明细仅留本地。

```bash
export CUDA_VISIBLE_DEVICES="" OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 HF_HUB_OFFLINE=1
python -m scripts.swe_read_probe prepare --data "$DEV" --archives "$SOURCES" --output tasks.json
python -m scripts.swe_read_probe predict --model "$MODEL" --adapter "$R8" --tasks tasks.json --output predictions
python -m scripts.score_swe_read --data "$DEV" --archives "$SOURCES" --tasks tasks.json --results predictions
```

## 8 题结果与覆盖率复核

四组各完成 8 次首次选择，命中同样 5 题。新仓库 3/4，旧题 2/4。R8 相对原模型净变化为 0 个百分点，按任务配对的保守 95% 区间为 −42.2 至 +42.2 个百分点。样本太少，无法断定两组能力等价。区间沿用 `scripts.audit_contracts.paired` 对净胜负率的 Bonferroni 方法，同仓库内任务可能相关。

| 权重与输入 | 有效调用 | 命中 | 总输入 / 输出 token | CPU 秒 |
| --- | ---: | ---: | ---: | ---: |
| 原模型 paths | 7/8 | 5/8 | 7721 / 246 | 173.97 |
| 原模型 lines | 8/8 | 5/8 | 8704 / 246 | 190.51 |
| R8 paths | 7/8 | 5/8 | 7721 / 246 | 178.89 |
| R8 lines | 8/8 | 5/8 | 8704 / 246 | 196.53 |

已知首次命中总数后，用保存的预测补做覆盖率分析。预先固定 K、过滤条件和词法排序规则，再单独读取参考路径。无模型的词法对照使用完全相同的候选与可见文本，依次比较完整路径、文件名、主文件名标识符、匹配目录数和证据行中按逆文档频率加权的标识符交集，平分保留 BM25 原顺序。两套词法对照各命中 4/8，新仓库 3/4，旧题 1/4。模型相对词法对照多 1 题，配对差值 95% 区间为 −42.0 至 +57.5 个百分点。

| 排序方法 | K=1 | K=3 | K=5 | K=8 |
| --- | ---: | ---: | ---: | ---: |
| BM25 原顺序 | 1/8 | 4/8 | 5/8 | 5/8 |
| 词法 paths、lines 各自 | 4/8 | 5/8 | 5/8 | 5/8 |
| 四组各自首次选择，后续由 BM25 补位 | 5/8 | 5/8 | 5/8 | 5/8 |

模型只做一次选择。表中最后一行 K 大于 1 时保留第一位，再按 BM25 去重补足，无效调用仍占第一位。补位不代表模型执行了多次读取。主指标包含每个参考文件，重命名按旧路径计。八题各改一个文件，全部在索引内，新建、原始快照缺失、被过滤的文件各 0 个。任一命中率、平均每题文件召回率、汇总文件召回率和全部文件覆盖率在这批题上恰好一致。多文件题 0 道，指标无定义。

按公开问题中是否出现带目录分隔符的 Python 文件名分组，提示可以与修复无关。前 640 token 和完整正文分组一致。

| 首次选择 | 有路径 | 无路径 | 有文件名（含路径） | 无文件名 |
| --- | ---: | ---: | ---: | ---: |
| BM25 | 1/5 | 0/3 | 1/6 | 0/2 |
| 两组词法对照各自 | 3/5 | 1/3 | 3/6 | 1/2 |
| 四组模型各自 | 4/5 | 1/3 | 4/6 | 1/2 |

三道失败题的参考文件均未进入前八个候选，其中两题的公开正文已有相应文件名。追加一行源码改善了调用有效性，但无法找回候选之外的文件。此次评分对任务包、排序和模型输出检查固定摘要，模型用时不计入输出摘要。原始文件及其完整校验清单保存在本地。

```bash
python -m scripts.swe_lexical --tasks tasks.json --model "$MODEL" --output lexical.json
python -m scripts.score_swe_coverage --data "$DEV" --archives "$SOURCES" --tasks tasks.json \
  --results predictions --lexical lexical.json --output coverage.json
```

## 其余 15 道开发题的候选检索对照

[Agentless 论文](https://arxiv.org/abs/2407.01489v2)于 2024-07-01 首发，[实现](https://github.com/OpenAutoCoder/Agentless)将定位、修复和验证分开。[LocAgent 论文](https://arxiv.org/abs/2503.09089v2)于 2025-03-12 首发，[实现](https://github.com/gersteinlab/LocAgent)用图连接文件、类、函数和依赖关系。这里先检验简单的文件名匹配，暂不引入图遍历或额外模型调用。该对照只能检验文件定位机制，无法衡量完整补丁的测试通过率。

固定使用同一 dev 版本中除上述八题外的全部 15 题，保留原仓库和版本，不按可达性删题。这些题与前一批有仓库重合，仍属开发诊断。两臂均使用完整问题、相同索引与 8 个候选位。一臂保持 BM25，另一臂优先保留正文中能按相对路径、最长唯一后缀或唯一文件名匹配的文件，两组内保持 BM25 顺序。裸文件名有重名时不提升。全部排序落盘并锁定摘要后才用另一进程独立评分。

预设判据为完整覆盖的题数增加，且没有原本完整覆盖的题目失去覆盖。另报任一命中、每题和汇总文件召回率、单文件与多文件组、文件名提示分组，以及只看可索引路径的辅助分母。无可索引路径的题目仅从辅助分母剔除。所有开发题及参考反馈均不进入训练，最终测试集保持封存。

```bash
python -m scripts.swe_path_retrieval --data "$DEV" --archives "$OTHER_SOURCES" --output rankings.json
sha256sum rankings.json > predictions.sha256
python -m scripts.score_swe_paths --data "$DEV" --archives "$OTHER_SOURCES" --results rankings.json \
  --sha256 "$(cut -d' ' -f1 predictions.sha256)" --output scores.json
```

### 冻结检索结果

15 题均为单文件题，15 个参考文件都在索引内，新建、缺失、过滤均为 0。主分母和可索引分母一致，多文件项仍无数据。前 8 名任一命中、完整覆盖、两种召回率均由 12/15（80.0%）升至 13/15（86.7%）。有文件名提示时为 6/7 → 7/7，未写文件名时均为 6/8。排序改变了 5 题，其中 3 题候选集合改变。完整覆盖新增 1 题，损失 0 题，达到预设检索判据，配对差值 95% 区间为 −25.2 至 +35.7 个百分点。

结果只支持保留一个检索候选方案。下一步在这 15 题冻结的两套排序上比较两种权重的真实首次选择，检验新增候选是否被选中、顺序改变是否造成回退。该检查属于同一批开发题的后续分析，不能代替跨仓库验证，也不能用于训练。

### 首次读取的四组复核

复用已锁定的 15 对排序，保留全部题目。原模型、R8 各自对 BM25 和文件名优先顺序做一次只显示路径的首次选择。沿用原来的模板、种子、批量、上下文和生成预算。四组各生成 15 次，完整问题只用于检索，选择时仍只显示前 640 token。运行前检查两组最长输入均为 1167 token。累计输入分别为 13249 和 13251 token。

事先约定主指标为全部 15 题的首次读取命中数。分别比较排序和模型的配对得失，另列排序发生变化的 5 题、合法调用数、截断、token 和耗时。只有两种权重下命中都增加、无逐题回退、合法调用数不降，才支持继续验证该检索方案。四组输出落盘后才在独立进程评分。此检查不改变训练门槛或默认权重。

```bash
python -m scripts.swe_path_choice --data "$DEV" --rankings rankings.json \
  --model "$MODEL" --adapter "$R8" --output choices
sha256sum choices/*.json > choices.sha256
python -m scripts.score_swe_choice --data "$DEV" --rankings rankings.json \
  --archives "$OTHER_SOURCES" --results choices --output first-read.json
sha256sum -c choices.sha256
```

### 15 题首次读取结果

两种权重在每套排序下的 15 条调用记录逐条相同。四组都合法读取 15 次，截断 0 次。每题一次选择，汇总如下。

| 权重 | 排序 | 首选命中 | 前 8 名覆盖 | 候选缺失 | 已覆盖但选错 | 总输入 / 输出 token | CPU 秒 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 原模型 | BM25 | 10/15 | 12/15 | 3 | 2 | 13249 / 466 | 341.72 |
| 原模型 | 文件名优先 | 11/15 | 13/15 | 2 | 2 | 13251 / 466 | 341.64 |
| R8 | BM25 | 10/15 | 12/15 | 3 | 2 | 13249 / 466 | 334.33 |
| R8 | 文件名优先 | 11/15 | 13/15 | 2 | 2 | 13251 / 466 | 334.07 |

15 题都是单文件改动，故表中的首选和前 8 名两列分别也是 K=1、8 的完整覆盖率、任一命中率、宏平均和微平均文件召回率。排序变化的 5 题中两种权重均由 3/5 到 4/5。唯一新增命中是 astroid-1978，原本未进入候选。两种权重均无退化，通过本次检索候选的复核条件。排序带来的配对变化为 +6.7 个百分点，保守 95% 区间为 −25.2 至 +35.7。换用 R8 的变化为 0，区间为 −25.3 至 +25.3。两种权重在相同任务上的结果不能合并为 30 个独立样本。

事后复核沿用最初八题的词法排序，输入为同样八个路径和前 640 token，不额外展示源码。原始首位在两套排序上各命中 6/15、7/15，词法重排为 7/15、8/15。两种模型相对对应词法重排均新增 3 题、损失 0 题，配对差值区间为 −22.0 至 +51.8 个百分点。两套排序下 pvlib-1606 和 astroid-1333 均有候选但选错。文件名优先后 sqlfluff-1733、1763 仍缺失候选。检索与选择都有改进空间，未观察到 R8 权重收益。无 Docker 环境，未执行修复测试。

```bash
python -m scripts.audit_swe_choice --data "$DEV" --rankings rankings.json --model "$MODEL" \
  --archives "$OTHER_SOURCES" --results choices --output lexical-audit.json
```

## 训练分区的文件选择预检

[CodeScout 原文](https://arxiv.org/html/2603.17829v1)和[官方代码](https://github.com/OpenHands/codescout)将软件工程任务转为定位任务，结合文件、模块和函数三个层次的 F1。本次只核验文件级单次读取。借鉴 [LocAgent](https://github.com/gersteinlab/LocAgent) 对定义与文件的关联，尝试用一个可见的定义名帮助区分候选。[CoHARL 原文](https://arxiv.org/html/2610.36469v1)于 2026-10-27 公开，利用执行轨迹修改多套工具环境，共享策略在不同环境中学习。这里仅比较同一权重在两种观察下的轨迹，尚未开展多环境联合训练。

使用 [SWE-Gym Lite 固定版本](https://huggingface.co/datasets/SWE-Gym/SWE-Gym-Lite/tree/f70b1a29ab120eb0a0ee7a1deb029825e735b2b0) 的 train 分区，见[项目说明](https://github.com/SWE-Gym/SWE-Gym)。限定 dask/dask、pydantic/pydantic、python/mypy，分别按 instance_id 字典序取前四题。抽取仅依赖仓库和 ID，12 个起始提交和问题均不同，仓库与上述开发题分离。数据卡未列出单独的数据许可，此处仅做本地只读预检，未发布数据、生成训练集或更新权重。原独立测试集封存。

两臂沿用文件名优先的八个候选和相同顺序。对照只给路径，另一臂为每个文件最多附一个公开问题前 640 token 中出现、同时由该文件声明的函数名或类名。按候选中出现该定义的文件数从少到多选取，同频优先取问题中靠前的名字。仅对源码做词法分析，不导入仓库。预检有 10/12 题出现匹配。两臂累计输入 10694、10841 token，最长分别 1162、1175 token。原模型、R8 均使用同一贪心配置，一次调用，上限 96 token，上下文 2048，CPU FP32，种子 42，批量 4。

四组落盘后独立读取训练参考改动。按任务比较新增命中与回退，另报输入、输出、耗时。只有路径组失败、同权重证据组在同题实际读到唯一参考文件，才记为一条可供复核的候选。相同实例跨权重去重，只保存指向已有预测的索引，不用参考答案构造调用。需看到跨仓库的独特纠正、净收益且无回退，才值得继续检查。即使满足也仅支持定位诊断，不能据此启动第 9 轮、替代权限路线门槛或声称修复成功。

```bash
python -m scripts.gym_read_probe --data "$GYM_TRAIN" --archives "$GYM_SOURCES" --model "$MODEL" \
  --adapter "$R8" --tasks gym-tasks.json --output gym-choices
sha256sum gym-tasks.json gym-choices/*.json > gym.sha256
python -m scripts.score_gym_read --data "$GYM_TRAIN" --archives "$GYM_SOURCES" \
  --tasks gym-tasks.json --results gym-choices --output gym-scores.json
sha256sum -c gym.sha256
```

### 首批 12 道训练题结果

四组均正确解析并读取 12 次，截断 0 次。每题只有一个参考文件，首次读取命中、完整覆盖和文件召回均为 7/12。在相同观察下，原模型和 R8 的逐题调用记录完全相同。

| 权重 | 观察 | 命中 | 输入 / 输出 token | CPU 秒 |
| --- | --- | ---: | ---: | ---: |
| 原模型 | 路径 | 7/12 | 10694 / 368 | 272.40 |
| 原模型 | 路径与定义名 | 7/12 | 10841 / 369 | 277.03 |
| R8 | 路径 | 7/12 | 10694 / 368 | 283.40 |
| R8 | 路径与定义名 | 7/12 | 10841 / 369 | 289.92 |

前八名覆盖 10/12，其中 7/10 首选正确。四组共有 5 道独立失败，按实例去重。两种权重增加定义名后都新增 0 题、退化 0 题，净变化的保守配对 95% 区间为 −30.6 至 +30.6 个百分点。没有产生符合规则的纠正轨迹，未达继续训练的条件。

| 仓库 | 四组均命中 | 未进入候选 | 在候选内但选错 |
| --- | --- | --- | --- |
| Dask | 6801、6818 | 10972、6626 | 无 |
| Pydantic | 5662、5706、6043 | 无 | 5386 |
| mypy | 10284、10308 | 无 | 10174、10382 |

两道 Dask 题的参考文件都已被索引。6626 是唯一随证据改变选择的题，两次均未命中。另三道选择错误中，只有 Pydantic 5386 的参考候选带有匹配的定义名。仅要求公开问题与声明名称精确匹配，不能充分提供区分文件的依据。训练诊断不计作正式修复分数。独立评分重放与保存的结果逐字节相同，扩展错误归因后原有各指标仍一致。

### 另三个训练仓库的对照方案

[RepoNav 原文](https://arxiv.org/html/2609.08355v1)于 2026-09-08 公开，[官方实现](https://github.com/CCChz233/reponav)比较片段检索与按文件组织的结构化导航。此次仅借用其中一项思路，检验与问题匹配的源码行所在的类或函数能否帮助区分文件。不实现整套树形导航，不增加交互轮数。[SWE-Gym 论文](https://arxiv.org/abs/2412.21139)和[实现](https://github.com/SWE-Gym/SWE-Gym)使用可执行环境和测试验证软件工程轨迹，当前验证只覆盖首次文件读取。

仍取同一版本的 SWE-Gym Lite train，限定 iterative/dvc、facebookresearch/hydra、modin-project/modin。按实例 ID 字典序各取前四题，共 12 题，取样在查看正文和补丁前固定。对照首批训练题检查仓库、起始提交、问题和实例 ID 均无重复。两批结果分别统计。预检不读取 SWE-bench 开发或最终评测答案。

原模型、R8 各比较三种观察，共六组。使用相同的八个候选和顺序，完整问题用于 BM25 和文件名优先检索。问题展示前 640 token，单次调用最多 96 token，上下文 2048，CPU FP32，种子 42，批量 4。每组单独统计实际输入、输出和耗时。

1. paths 只展示路径。
2. lines 在每条路径后展示最多 32 token 的源码。按可见问题词的逆文档频率之和选择一行，只看每行前 200 字符，同分选最早出现者，无匹配留空。
3. scoped 在同一行后附上由 Python 语法树解析出的所属类或函数名，合计最多 48 token。没有所属定义或解析失败时保持原行。仓库代码不导入、不执行。

主要比较 scoped 与 lines，同时报告相对 paths 的逐题得失。六组全部落盘后才在单独进程读取训练补丁。只有同一权重的两个对照都选错而 scoped 实际读对唯一参考文件，才记为纠正候选。跨模型按实例去重。仅当多仓库有独特纠正且两种权重相对各自两个对照均有净收益、无退化，才值得继续复核。预检不会自动启动训练，不改变权限路线的晋级条件或默认权重。

```bash
python -m scripts.gym_read_probe --scope --data "$GYM_TRAIN" --archives "$SCOPE_SOURCES" \
  --model "$MODEL" --adapter "$R8" --tasks scope-tasks.json --output scope-choices
sha256sum scope-tasks.json scope-choices/*.json > scope.sha256
python -m scripts.score_gym_read --scope --data "$GYM_TRAIN" --archives "$SCOPE_SOURCES" \
  --tasks scope-tasks.json --results scope-choices --output scope-scores.json
sha256sum -c scope.sha256
```

### 第二批 12 题结果

六组完成后用冻结程序重放，评分文件逐字节一致。12 道都是单文件题，每题八个候选，完整覆盖和文件召回率均为 10/12。两种权重在每种观察下的逐条输出完全相同，因此独立任务数为 12。下表的首选成绩也是 K=1 的完整覆盖率和文件召回率。

| 观察 | 原模型及 R8 各自首选命中 | 有效调用 | 候选有目标但未命中 | 输入 / 输出 token | 原模型 / R8 CPU 秒 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 路径 | 7/12 | 11/12 | 3 | 10192 / 362 | 250.51 / 258.44 |
| 加源码行 | 6/12 | 12/12 | 4 | 11723 / 368 | 276.94 / 286.75 |
| 再加所属定义 | 5/12 | 12/12 | 5 | 12148 / 367 | 285.35 / 294.74 |

DVC 1808、Modin 6400 未进入候选，后者在纯路径组的调用也无效，只计一次失败。没有截断。Hydra 1006 和 1661 在三种观察下均选错。路径换成源码行后，DVC 1661 由错转对，Modin 5940、6298 由对转错。再加所属定义仅新增 DVC 1681 一次退化。相对路径，带所属定义组净变化 −16.7 个百分点，保守配对 95% 区间为 −61.0 至 +38.4。小样本不足以推断总体退化。

DVC 1661 在普通源码行组已通过。按两个对照都失败的预设条件，所属定义没有独特纠正候选。保留原路径基线，停止继续调整单次定位提示。两批任务均未执行仓库修复测试。

## 从定位转向有反馈的局部修复

[SWE-Gym 论文](https://arxiv.org/abs/2412.21139)于 2024-12-30 首发，[官方实现](https://github.com/SWE-Gym/SWE-Gym)使用仓库环境和测试验证轨迹。[SWE-smith 论文](https://arxiv.org/abs/2504.21798)于 2025-04-30 首发，[官方代码](https://github.com/SWE-bench/SWE-smith)构造使已有测试失败的训练任务。这里先复现一项公开故障，并确认已有回归用例通过。沿用 [CodeScout 的小模型定位工作](https://github.com/OpenHands/codescout)区分定位与实际修复的指标。参考 [CoHARL 的轨迹反馈方案](https://arxiv.org/html/2610.36469v1)，只改变首轮编辑后的可见反馈，没有在线修改工具或训练策略。

按公开描述中明确的模块、函数和标准库依赖选取 SWE-Gym Lite train 的 pydantic__pydantic-8316。该题与前两批实例和版本不同，与首批有仓库重合，只用于训练预检。[原始模块](https://github.com/pydantic/pydantic/blob/20c0c6d9219e29a95f5e1cadeb05ec39d8c15c24/pydantic/alias_generators.py)和[原有用例](https://github.com/pydantic/pydantic/blob/20c0c6d9219e29a95f5e1cadeb05ec39d8c15c24/tests/test_utils.py)固定在同一提交。读取实例 ID、起始提交和问题描述三列。只处理公开问题中 Additional Notes 之前的 to_snake 部分。未读取参考修复、测试补丁或独立评估数据。

当前环境缺少 Docker，unshare 与现有 bubblewrap 均无法建立用户命名空间。没有改变宿主权限。这个预检只验证一小类可解释的函数体。项目的 read_file 和 edit_file 在临时副本上工作，仅接受目标函数体变更。独立 Python 子进程使用 [libseccomp](https://man7.org/linux/man-pages/man3/seccomp_load.3.html) 限制系统调用，限制 CPU、内存和墙钟时间，读取请求前检查文件访问已被禁止。验证器只解释受限的字符串赋值、正则替换及小写转换，不导入目标仓库，不执行生成的 Python。超出解释器范围的实现记为无法验证，可能漏掉正确实现。它不适用于任意仓库代码执行。

预检复现了原始故障。3 个可用于反馈的样例全失败，从原仓库 test_camel2snake 读取的 17 组输入输出全部通过。没有运行 pytest 仓库套件。最终检查另加 5 个未展示的本地变体。该实验属于预定位、函数级行为检查，不能作为 SWE-Gym 或 SWE-bench 官方解决率。

每种权重共用一次首轮输出。第二轮均展示编辑后的目标函数、上次回复和工具状态。反馈组另给首条公开样例失败信息或全部通过状态。两种权重各自比较两臂，CPU FP32、种子 42、贪心、每臂两轮，每轮最多输出 320 token，上下文 2048。保存两条共享首轮和四条第二轮后独立重放评分。三组共 25 项须全部通过，分别记录首轮成功、纠正和退化。一个实例最多计为一道任务，不触发训练或默认模型切换。

复现时将固定 train.parquet 和以完整提交号命名的 .tgz 放在同一目录。需要 Linux、可用的 libseccomp.so.2 和已有训练环境。预检失败时停止，不回退到直接运行候选。

```bash
set -e
export CUDA_VISIBLE_DEVICES="" HF_HUB_OFFLINE=1 OMP_NUM_THREADS=4
python -m scripts.gym_feedback preflight --root "$PILOT"
python -m scripts.gym_feedback predict --root "$PILOT" --model "$MODEL" --adapter "$R8" --output predictions
sha256sum predictions/*.json > predictions.sha256
python -m scripts.gym_feedback score --root "$PILOT" --results predictions --output scores.json
sha256sum -c predictions.sha256
```

### 首次修复实验结果

四组在首轮和末轮均得出同一结果。3 个公开样例通过 0 个，17 个原有回归用例全部通过，5 个未展示的本地变体通过 0 个。没有编辑被应用，回归通过仅反映原始文件的行为。每种权重的两种反馈条件复用同一条首轮记录。独立评分重放与原输出逐字节相同。

| 权重 | 第二轮观察 | 总输入 / 输出 token | 两轮 CPU 秒 | 两轮截断 |
| --- | --- | ---: | ---: | ---: |
| 原模型 | 编辑状态 | 1698 / 640 | 211.84 | 2/2 |
| 原模型 | 编辑状态和公开测试 | 1720 / 640 | 212.34 | 2/2 |
| R8 | 编辑状态 | 1698 / 640 | 214.26 | 2/2 |
| R8 | 编辑状态和公开测试 | 1720 / 640 | 214.50 | 2/2 |

耗时按每臂计入共享首轮。去重后实际生成 6 次，每次都耗尽 320 token，解析器拒绝了全部调用。旧解码器只保存了空字符串和截断标记，无法判断截断前是否写出了完整工具标签。没有可单独归因为格式错误的未截断输出。反馈组收到的是未修改文件上的真实失败信息。当前没有证据说明反馈能否纠正一条已成功应用的错误编辑。

### 同预算函数体编辑对照

[To Diff or Not to Diff? 原文](https://arxiv.org/html/2604.27296v1)于 2026-04-30 公开，[AdaEdit 实现](https://github.com/nju-websoft/AdaEdit)包含按块或函数改写的格式与自适应格式选择。这里仅检验一种固定的函数体接口，未训练模型选择格式。

用相同分词器对原文做等长回写的序列化测量，包括工具标签和一个 EOS。原接口重复完整函数需要 334 token，重复实现部分需要 220 token，仅重复首条实现语句需要 130 token。新接口只输出实现部分需要 108 token。这些是格式开销探针，不能还原上轮模型输出。回写不变内容仍会被编辑工具拒绝。

新接口 replace_body 仅接受一个 body 字符串。路径、函数签名和文档字符串从已核验的文件绑定，旧实现取自当前快照。将统一缩进后的新实现交给原 edit_file 权限及匹配流程，拒绝附加路径、多调用和截断回复。只在实验中保留截断前缀供本地诊断，不用于编辑或第二轮输入。仍由原受限解释器核验，不执行生成的任意 Python。

沿用原题、两种权重、共享首轮、两种反馈、输出上限、25 项检查和隔离评分。首轮输入为 738 token。分别检查能否应用编辑、能否通过全部检查。仅当首轮失败、状态对照失败而反馈组通过全部检查时，才记录为反馈带来的净纠正。该题只计一次，不触发训练。用新的输出目录运行上一节的 predict 和 score，在两个子命令后均加 `--compact`。保留原始结果用于对照。

### 精简接口结果

每次输出仍限制在 320 token。两种权重都在首轮生成了同一条有效调用，148 token 即完成编辑。第二轮不论是否反馈测试结果都用 2 token 回复 DONE。去重后的 6 次生成均未截断，2 次首轮调用都已应用，另 4 次为正常结束。两种权重给出的修复内容相同。首轮和最终状态均通过公开样例 3/3、上游回归用例 17/17、未反馈本地变体 5/5。预检和完整评分重放与原文件一致。

| 权重 | 第二轮观察 | 总输入 / 输出 token | 两轮 CPU 秒 |
| --- | --- | ---: | ---: |
| 原模型 | 编辑状态 | 1692 / 150 | 68.82 |
| 原模型 | 编辑状态和公开测试 | 1697 / 150 | 68.73 |
| R8 | 编辑状态 | 1692 / 150 | 69.03 |
| R8 | 编辑状态和公开测试 | 1697 / 150 | 69.19 |

与原接口相比，成功应用的首轮从 0/2 到 2/2，截断从 6/6 到 0/6。两种接口的 schema 和相应说明不同，无法单独估计节省输出长度的贡献。按任务计只有 1 道成功，反馈带来的独立纠正为 0。没有证据表明 R8 改善了这个结果，也没有用它启动训练。

## 在新仓库分开比较接口和反馈

[SWE-Edit 原文](https://arxiv.org/html/2604.26102v2)于 2026-04-28 首发，5 月 26 日修订。[官方实现](https://github.com/microsoft/SWE-Edit)区分查看与编辑，并研究在文本替换和整文件重写之间选择。这里保留两套固定工具，先检查适用范围，不训练选择策略。

使用 [SWE-smith 固定训练分区](https://huggingface.co/datasets/SWE-bench/SWE-smith/tree/ea6d7173829c7ec8fa16c22055699ff2e9188091/data)的第一个分片。根据公开描述和[有缺陷的任务分支](https://swesmith.com/guides/create_instances/)选定能用受限解释器检查的两个函数。两题是公开仓库上合成的故障，属于训练诊断。只读取仓库名、实例 ID 和问题描述三列，不读补丁或上游测试标签。按公开名称预定位，只展示对应分支的单个问题函数。另一个候选 split_by 的描述要求按谓词分组，文档字符串描述的是按连续前缀切分，已在生成前排除。

| 训练实例 | 缺陷版本 | 函数 | 基线公开失败 | 本地回归通过 | 额外未反馈检查 |
| --- | --- | --- | ---: | ---: | ---: |
| pytest-dev__iniconfig.16793ead.func_basic__gh3fa9af | 5918afa27e113d1e71789952ac7365d7fca10320 | iscommentline | 3/4 | 3/3 | 6 |
| Suor__funcy.207a7810.func_basic__8p9pyy4c | d4376fb01d4012dc609c40098695524b7d55898d | split_at | 2/2 | 3/3 | 6 |

原模型与 R8 分别使用 edit_file 和 replace_body，每种配置在共享首轮后比较编辑状态和公开测试反馈，共八组。每轮最多输出 320 token，上下文 2048，CPU FP32，批量 2，贪心，种子 42。工具都通过原来的临时副本和权限流程，禁止改变签名及已有文档字符串。第二轮只能看到第一处公开失败、通过状态或无法验证的提示，额外检查及回归结果不进入模型上下文。

独立进程只解释允许的字符串、切片和迭代器操作。输入使用本地构造的行为检查，包括一次性迭代器。不运行模型代码或完整仓库测试。只有实际修改且全部检查通过才算函数级成功。仅在同一权重和接口下首轮与状态组都失败、反馈组成功时记为反馈纠正，按任务跨组去重。每个条件单列成本和退化，不能当作官方基准分数。

复现时将第一个分片命名为 part0.parquet，两个缺陷版本的 GitHub 源码压缩包放在 sources 目录下，文件名为对应完整提交号加 .tgz。预检与生成使用已有 CPU 环境，保存 4 个首轮批次和 8 个第二轮批次后再评分。

```bash
set -e
export CUDA_VISIBLE_DEVICES="" HF_HUB_OFFLINE=1 OMP_NUM_THREADS=4
python -m scripts.score_smith_feedback --root "$SMITH" --output base.json
python -m scripts.smith_feedback --root "$SMITH" --model "$MODEL" --adapter "$R8" --output predictions
sha256sum predictions/*.json > predictions.sha256
python -m scripts.score_smith_feedback --root "$SMITH" --predictions predictions --output scores.json
sha256sum -c predictions.sha256
```

### 两个训练函数的对照结果

8 组均通过 1/2，独立反馈纠正 0 题，首轮已经通过的任务退化 0 题。共生成 24 条回复，其中 8 次首轮编辑和 3 次二轮编辑在临时副本中应用，13 次回复 DONE，截断 0 次。工具接受一次文本替换并不保证替换后的函数可以验证。原始结果用冻结评分器重放后逐字节一致。

* Funcy 的 split_at 在四种首轮组合中都通过了 2/2 公开检查、3/3 回归和 6/6 未反馈检查。两种反馈下都保持通过，因此没有反馈纠正。
* iniconfig 的 iscommentline 在八组中均未通过。原接口下两种权重改了空白处理，却保留了相反的成员判断，首轮成绩依次为 0/4、0/3、0/6。原模型使用精简接口时改了成员判断，却仍只清除尾部空白，首轮为 3/4、0/3、4/6，原本正确的缩进注释被改错。R8 在精简接口中又输出了一次函数定义，产生嵌套函数，超出受限解释器范围。只给编辑状态的第二轮均选择 DONE。
* 给出首个公开失败样例后，三次二轮编辑都增加了空字符串判断。原评分器将这些结果标为无法验证。另以 `--guards` 在相同预测上复核，只增加对字符串变量判空后返回布尔常量的解释。三次结果各自与首轮通过数相同。R8 的嵌套函数仍无法验证，未获通过。原始评分保持不变。

| 权重与接口 | 状态组输入 / 输出 token | 反馈组输入 / 输出 token | 两题 CPU 秒（状态 / 反馈） |
| --- | ---: | ---: | ---: |
| 原模型 edit_file | 3293 / 294 | 3314 / 419 | 134.0 / 189.9 |
| 原模型 replace_body | 2705 / 98 | 2728 / 149 | 67.7 / 90.4 |
| R8 edit_file | 3293 / 294 | 3314 / 429 | 133.7 / 194.5 |
| R8 replace_body | 2730 / 110 | 2744 / 110 | 69.5 / 69.9 |

每臂计入共享首轮，不能相加推算实际总耗时。精简接口减少了生成开销，未提高两题的完整通过率。这个预定位的函数级实验不能证明通用修复或训练收益。当前仍缺 Docker、Podman 和可用的用户命名空间，未运行官方全仓库评测。

### 已有首轮上的公开测试反馈复核

[PAIR-Bench 原文](https://arxiv.org/abs/2607.01360)于 2026-07-01 发布，区分反馈指向的失败场景与提示深度，同时衡量保留既有正确行为的能力。本次只改变公开信息的展示范围。对可以验证且公开检查失败的首轮修改，展示同一组公开检查的修改前后状态以及失败时的期望与实际输出。没有使用回归或未展示输入生成反馈。[2026-12-20 的反馈可靠性研究](https://arxiv.org/abs/2612.33596)讨论了测试错误导致的误导风险。这里的检查为本地行为约定，没有读取参考修复做校准，结论仅适用于这些检查。

复用原 4 份首轮和 8 份对照批次，保持权重、顺序、批量、上下文和生成预算不变。整批观察相同时复用对应预测并记录来源。第二轮输入在原模型和 R8 的原接口上各增加 65 token，原模型的精简接口增加 45 token，R8 精简接口的整批观察不变。统一用相同的受限判空扩展复核三种反馈。只有首轮、状态组及原反馈组均失败而新组完整通过才记录新增任务，同时记录任何回退。按任务去重，不将同一训练题上的事后诊断计作独立评估。

```bash
set -e
sha256sum -c predictions.sha256
python -m scripts.smith_feedback --root "$SMITH" --model "$MODEL" --adapter "$R8" \
  --replay predictions --output changes
sha256sum changes/*.json > changes.sha256
python -m scripts.score_smith_feedback --root "$SMITH" --predictions predictions \
  --guards --changes changes --output compared.json
sha256sum -c predictions.sha256 changes.sha256
```

### 全部公开样例的反馈结果及复评

在 4 种模型和接口组合上，只给状态、给首个失败、给全部公开样例对照均为 1/2。首轮通过的 split_at 在每组都保持公开 2/2、回归 3/3、未反馈 6/6。没有新增完整修复、整题退化或截断。下表只列全部公开样例反馈后的 iscommentline，成本包含同批两题和共享首轮。

| 模型和接口 | 公开 | 回归 | 未反馈 | 输入 / 输出 token | 新增二轮生成秒数 |
| --- | ---: | ---: | ---: | ---: | ---: |
| M0 edit_file | 1/4 | 0/3 | 2/6 | 3379 / 417 | 85.80 |
| M0 replace_body | 3/4 | 0/3 | 4/6 | 2773 / 149 | 45.73 |
| R8 edit_file | 1/4 | 0/3 | 2/6 | 3379 / 417 | 87.23 |
| R8 replace_body | 未验证 | 未验证 | 未验证 | 2744 / 110 | 复用 |

两个 edit_file 结果都把两种注释字符当成一个连续前缀。相比仅反馈首个失败，公开从 0/4 到 1/4，未反馈从 0/6 到 2/6。M0 的精简接口只去掉尾部空白。这三组均未保住缺陷版本已能识别的三个缩进注释。R8 精简接口产生嵌套函数，超出受限解释器范围，整批反馈相同，直接复用。没有足够的纠正轨迹支持训练。

[Agent Error Dataset](https://arxiv.org/abs/2609.40111) 于 2026-09-30 首发，保留轨迹和执行信息，并在支持重放时从相同状态比较纠正和重试。这里保留原通过判据与预测，单独记录检查结果。任一组缺失、超时或不支持均记为未验证。其余按全部通过或存在行为错误划分。只有首轮确实编辑、首轮和较弱对照全部确认有错、对照调用有效、目标组再次编辑且全部通过时才计独有语义纠正。未验证转为通过单列，首轮通过后无法再验证也与确认退化分开。

已用已知正确、错误和超出语法范围的输入检查评分器。原版、支持判空的复评、全部公开样例对照三批冻结预测的历史字段均重现。最后一批中，每种反馈方式的 8 条记录均为 4 条通过、3 条确认错误、1 条未验证，未验证转为独有通过 0 条。每批只涉及两个独立任务。

### 两个独立训练仓库的数值行为预检

沿用上述 [SWE-smith 官方实现](https://github.com/SWE-bench/SWE-smith)的缺陷分支和同一训练分片。另选边界比较与坐标顺序两个任务，检查反馈能否纠正可验证的错误，同时保留既有行为。仅按公开描述预定位，不加载上游代码，不读取参考补丁。受限解释器只对指定字段做比较，或解释四项解包、浮点转换和字面量异常返回。语法范围外的合法实现也可能无法验证。

| 训练实例 | 缺陷版本 | 基线公开失败 | 回归通过 | 未反馈检查数 |
| --- | --- | ---: | ---: | ---: |
| jd__tenacity.0d40e76f.func_basic__uyzg7360 | e4337cefbaf78228089019f78192225b35d89ec5 | 1/3 | 3/3 | 6 |
| pdfminer__pdfminer.six.1a8bd2f7.func_basic__7m2sf1xf | 943b6ed3e8986c53e589f5fbb9fee55198bffa1c | 2/2 | 3/3 | 6 |

在独立目录复现，沿用分片和压缩包命名规则。固定两种权重、两种接口、三种反馈，按模型与接口共享首轮，继续使用相同的两轮预算和解码配置。保存预测后再统一评分。只做本地函数级诊断，未运行官方 SWE-bench 仓库测试，不用于晋级。

```bash
set -e
export CUDA_VISIBLE_DEVICES="" HF_HUB_OFFLINE=1 OMP_NUM_THREADS=4
python -m scripts.score_smith_feedback --numeric --root "$SMITH" --output base.json
args=(--numeric --root "$SMITH" --model "$MODEL" --adapter "$R8")
nice -n 15 python -m scripts.smith_feedback "${args[@]}" --output predictions
sha256sum predictions/*.json > predictions.sha256
nice -n 15 python -m scripts.smith_feedback "${args[@]}" --replay predictions --output changes
sha256sum changes/*.json > changes.sha256
python -m scripts.score_smith_feedback --numeric --root "$SMITH" --predictions predictions \
  --changes changes --output scores.json
sha256sum -c predictions.sha256 changes.sha256
```

### 数值任务的冻结结果

四份首轮批次、八份第二轮批次和四份复用记录均通过校验。三态评分器重放的输出与原评分文件逐字节一致。原模型与 R8 在同一工具和反馈条件下生成的动作完全相同。每轮上限 320 token，实际截断 0 次。下表对两种权重都成立，依次报告公开、回归和未反馈检查。

| 函数 | edit_file 首轮 | replace_body 首轮 | 状态、首错和全部反馈后的结果 |
| --- | --- | --- | --- |
| Tenacity 重试边界 | 3/3、3/3、6/6 | 未验证 | 各自保持首轮结果 |
| pdfminer.six 坐标顺序 | 2/2、3/3、6/6 | 2/2、3/3、6/6 | 各自保持首轮结果 |

原接口 2/2，精简接口 1/2，每组的第二轮均回复 DONE。每种权重在两题上的总输出依次为 323 和 152 token。仅状态时输入 3865 和 3331 token，首错反馈时 3875 和 3345 token。没有可展示的公开失败，全部反馈与首错反馈相同，四批均直接复用。因此这里没有比较两种不同失败信息的机会。独有语义纠正、未验证转通过、首轮通过后退化均为 0，完整通过都来自首轮。

另对两批共四个训练函数做事后接口检查。仅在没有文档字符串、单次调用、完整重复固定签名、下面只有缩进内容时尝试移除这一行。重新使用原工具解析、权限检查和受限评分。只重放相同首轮，不生成第二轮，不改变生产接口。两种权重精简接口分别从 2/4 到 3/4，均是同一个 Tenacity 任务从未验证变为通过。R8 的注释识别从未验证变成确认错误，公开 3/4、回归 0/3、未反馈 4/6。原 edit_file 在两种权重上均已达 3/4，没有超出该对照。该规则只保留为诊断。

### 公开训练轨迹的可验证性筛查

[SWE-smith 论文](https://arxiv.org/abs/2504.21798)于 2025-04-30 首发。[官方流程](https://swesmith.com/guides/train_swe_agent/)在仓库环境评分后筛选成功轨迹用于监督训练。本次取[固定轨迹版本](https://huggingface.co/datasets/SWE-bench/SWE-smith-trajectories/blob/08e109b4a59eaeebf80e4675cd125d42e7ac99a4/README.md)中体积最小的工具调用分片 04，按实际元数据统计。该分片有 3012 条记录、2600 个不同任务，其中 1255 条记录标为已解决。未混入 XML 或其他分片的副本。

先与上述固定训练分区小于 17 MB 的 9 个分片精确匹配实例及带版本的仓库名称。根据训练元数据选定 23 个仓库，排除既有 SWE-bench Lite 开发仓库、已用的 SWE-Gym 和四个 SWE-smith 诊断仓库。只分析匹配行的消息结构，不读取参考补丁列，不执行任何命令，不使用最终评估数据。按任务计数，后面各列可能重叠。

| 上游状态 | 任务 | 有 Python 替换确认 | 同路径多次替换 | 匹配失败后同路径替换成功 | 配对测试信号 | 另排除可见测试替换后 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 已解决 | 100 | 100 | 78 | 7 | 9 | 7 |
| 未解决 | 158 | 157 | 114 | 24 | 1 | 1 |

配对测试信号要求同一 Python 路径在 pytest 失败摘要前后都有替换确认，随后同一命令报告通过。额外按文件名排除可见的测试替换。其他命令仍可能改变测试或环境，摘要也未验证测试集合与退出码。上游未解决组同样存在这种信号。7 道已解决候选分布在 6 个仓库，本地独立确认语义纠正仍为 0。候选只用于后续复核，未导出训练集。

轨迹卡标注 MIT。按实例版本核对了六个上游快照的根许可文件，均含 MIT 条款，包括 [exceptiongroup](https://github.com/agronholm/exceptiongroup/blob/0b4f49378b585a338ae10abd72ec2006c5057d7b/LICENSE)、[typeguard](https://github.com/agronholm/typeguard/blob/b6a7e4387c30a9f7d635712157c889eb073c1ea3/LICENSE)、[textdistance](https://github.com/life4/textdistance/blob/c3aca916bd756a8cb71114688b469ec90ef5b232/LICENSE)、[python-markdownify](https://github.com/matthewwithanm/python-markdownify/blob/6258f5c38b97ab443b4ddf03e6676ce29b392d06/LICENSE)、[radon](https://github.com/rubik/radon/blob/54b88e5878b2724bf4d77f97349588b811abdff2/LICENSE)及 [deepdiff](https://github.com/seperman/deepdiff/blob/ed2520229d0369813f6e54cdf9c7e68e8073ef62/LICENSE)。未核清轨迹中可能包含的第三方材料，不分发轨迹。[SWE-Gym 的 OpenHands 轨迹](https://huggingface.co/datasets/SWE-Gym/OpenHands-Sampled-Trajectories/tree/baf3a4e4bff514d48ddc08a93a2ade5c126212c7)未见明确的数据集许可字段，暂不采用。

复现时先核验原两批预测摘要。将固定版本的训练分片及轨迹分片按原文件名放在同一目录，脚本验证每份 SHA-256，只输出统计。

```bash
python -m scripts.audit_smith_body "$STRING_RUN" "$NUMERIC_RUN"
python -m scripts.audit_smith_traces "$PARQUET_DIR"
```

下一步需要可用的受隔离仓库测试环境。当前没有 Docker、Podman 或 bwrap，非特权用户命名空间也不可用。应在相同缺陷版本上固定测试、检查失败编辑和后续修改，剔除改动测试或无法复现的记录。若取得充分的独立纠正轨迹，再按仓库和版本隔离未见任务，比较等量只含成功编辑和包含纠正过程的训练数据。保持原模型和原工具基线，用相同轮次、输入和输出预算交叉比较训练前后与接口规则开关，按完整测试通过和回归判定。当前没有启动训练，也没有官方完整仓库修复成绩。

### 隔离回放前的分区冻结

固定上节的 7 条候选及另 4 个仓库的内部开发任务。仍使用同一批训练分片，最终评测集保持封存。初稿按每仓库各两道 func_basic 和 combine_file 取样，16 题中有 4 题缺少题面，初稿未推理、未评分。xmltodict 仅有一道具备题面的 combine_file。第二版先排除空题面，各仓库按类别内 SHA-256 升序固定两道 func_basic 和一道 combine_file，排序输入为 `mew-dev-v2:` 加实例 ID。四个开发版本为 parso 338a5760、soupsieve a8080d97、mistune bf54ef67、xmltodict 0952f382。冻结后保留 12 题分母，环境失败单列，不按结果补题。

脚本核验来源，沿用已筛选的 6 个候选仓库，检查实例 ID、轨迹 ID、仓库隔离、镜像名和规范化题面摘要。19 个任务均有不同的题面摘要。这里只检测规范化后完全相同的题面，不能排除语义近似。开发选择不读取参考补丁、预期测试或开发轨迹内容。镜像名是数据集元数据，执行前仍需核实镜像内容摘要和任务缺陷版本。

```bash
umask 077
python -m scripts.freeze_smith_panel "$PARQUET_DIR" "$PRIVATE_DIR/panel.json"
```

两次运行得到相同的清单摘要 `2df3d621702c524f2d72863c4cf26e735ea664a90bc5ae5caa9f77ea7b35107d`。已存在的清单与重建结果不一致时直接停止。仅恢复离线分区，不运行轨迹或更新权重。

待具备经授权的独立评测环境后，先用固定控制检查文件、网络和进程隔离。在无凭据、无宿主工作目录挂载、断网且有资源上限的一次性实例内，用同一组受保护的测试复核缺陷、失败编辑、候选修改及回归。不得直接执行轨迹中的命令。记录环境摘要、退出状态与测试集合，无法复现的样本不计入训练。当前 7 条均待复核，确认数为 0。原模型保持默认，训练门槛不变。

### 7 条候选的本地隔离回放

运行环境本身在容器内。这里用普通用户启动一次性 QEMU 系统虚拟机，未使用嵌套 Docker、KVM、宿主卷或设备透传。虚拟机没有网卡，内存 2048 MiB，1 个虚拟 CPU。每份镜像仅含固定系统组件、依赖、单题源码与测试。评测使用非特权用户和只读源码，临时写入限于内存盘，限制进程、文件和执行时间。启动器清空继承环境，以 Landlock 限定读取范围并用 seccomp 禁止新建网络连接等操作。内外控制均失败即停。虚拟机使用 TCG 软件模拟，[QEMU 的安全说明](https://www.qemu.org/docs/master/system/security.html)列出了其限制。本实现仅供本批经筛选的公开训练任务使用，不对不可信用户开放执行服务。

固定 Ubuntu 24.04 x86-64、Python 3.12、QEMU 8.2.2、内核 6.8.0-163、pytest 8.3.4。与上游容器运行环境有差别。控制使用训练分区 Funcy 8p9pyy4c，缺陷版准确复现 1 个预期失败，保留 202 个通过，正确版为 203/203。缺陷分支缺少部分测试文件，首次未补齐测试时仅发现 159 个通过，不能复现缺陷。补齐方法固定为仅从对应上游版本恢复缺少的测试，已有测试内容不同则终止。控制组只变更 funcy/seqs.py。

固定 7 条记录的轨迹补丁列有 5 项为空、2 项指向无关项目。评测按实例和轨迹 ID 同时匹配，使用已确认的单文件文本替换，要求原文唯一。对换行包裹的多行参数，在完全匹配失败时仅允许两侧各移除一个分隔换行。临时复现脚本及记录中的命令均不执行。对每题构建原始故障、最后一个有对应通过记录的失败状态、最终代码三份独立镜像。预期测试列表留在虚拟机外。只有原始失败集合准确复现、先前修改有确认失败、最终预期测试全通过且无其他失败，才计为可验证纠正。缺项、跳过预期测试、环境或收集异常均不计成功。结果是本地训练诊断，不能用于宣称官方 SWE-bench 成绩，也不触发训练或晋级。

复现需单独的私有目录。按 scripts/smith_vm 下两个校验清单准备 Ubuntu 签名仓库的 deb 文件、PyPI 二进制 wheel 和 GitHub 的 tar.gz 归档。编号 0 至 6 对应冻结清单顺序，缺陷提交见 stage.py 的 REVS。参照归档按上游仓库名及清单中的版本取得。控制的两个提交也在 stage.py 中固定。仅在可信且干净的目录中运行，原始数据、虚拟机和评测输出不进入 Git。以下命令使用项目根目录 PROJECT、工作目录 WORK、训练分片目录 PARQUET_DIR、冻结清单 PANEL，Python 需有 pyarrow。重新运行最后一行可复核并复用同一清单下已完成的日志。

```bash
set -eu
umask 077
cd "$WORK"
cp -r "$PROJECT/scripts/smith_vm" bin
sha256sum --quiet -c bin/vm.sha256 bin/inputs.sha256
mkdir vm
while read -r digest file; do dpkg-deb -x "$file" vm; done < bin/vm.sha256
PYTHONPATH="$PROJECT:$PROJECT/src" python bin/stage.py "$PARQUET_DIR" "$PANEL"
sha256sum plan.json bin/*.py bin/init $(find vm -type f | sort) > locked.sha256
CUDA_VISIBLE_DEVICES="" nice -n 12 /usr/bin/python3 -B bin/run.py
```

首次回放中，两条 Markdownify 候选的原始失败集合分别有 8 项和 2 项，先前编辑分别通过其中 7 项和 0 项，最终均全通过，原有回归分别保留 67/67 和 73/73。ExceptionGroup 源码归档缺少 flit_scm 生成的版本文件，首次收集不到测试。修订版在三份源码中一致写入仅标记本地版本的模块，可在新工作目录的 stage.py 命令后加 `--only 0` 单独重建，仍须先通过好坏控制。Radon 原始版本额外失败 28 项，保留为未确认。以上为局部中间结果。
