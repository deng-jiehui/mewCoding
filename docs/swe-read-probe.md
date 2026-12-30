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
