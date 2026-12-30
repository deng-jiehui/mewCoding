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
