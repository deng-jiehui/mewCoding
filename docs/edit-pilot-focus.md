# 第四轮的 LoRA 生效了吗

2026-12-29，单张 RTX 4090 D，Qwen3.5-4B。结论是适配器已生效，尚无任务成功率提升的证据。保留原模型和原编辑工具。下文 M1 代表第 4 轮候选，与[首轮对照](edit-pilot.md)的 M1 不同。

## 固定输入检查

第 4 轮仍使用 12 步、每步 4 次采样、种子 42、学习率 1e-5。训练耗时 40.87 秒，PyTorch 分配峰值 8.63 GiB。训练采样 33/48 通过。4/12 组有分差，恰好也是非零梯度的四步，梯度范数约 0.552、0.848、0.552、0.490。四道本地开发题仍为 3/4，逐条输出未变。

独立重载四份 adapter，在第 4 轮训练记录的第一条成功样本上，以相同输入逐位置比较下一 token 的 logits。输入用固定成功输出作为前缀，共 69 个位置。每次关闭 adapter 的结果都与加载前逐元素相同。第 4 轮 80 个初始为零的 LoRA B 矩阵共 5,767,168 个元素，保存时均非零。

| 轮次 | 平均绝对 logit 差 | 最大绝对差 | 首选 token 改变位置 |
| --- | ---: | ---: | ---: |
| 1 | 0.05756 | 1.8750 | 0/69 |
| 2 | 0.05165 | 1.6875 | 0/69 |
| 3 | 0.05612 | 1.3008 | 0/69 |
| 4 | 0.05477 | 1.5313 | 0/69 |

这是训练样本上的加载与数值检查。它只能说明参数影响了预测分数。没有根据这个样本判定泛化能力。

```bash
python scripts/probe_edit_adapter.py --model "$MODEL" --train "$TRAIN_JSONL" \
  --samples "$SAMPLES_JSONL" --adapters "$A1" "$A2" "$A3" "$A4" --output probe.json
```

## 换两道仓库开发题

[SWE-bench Lite 固定 dev](https://huggingface.co/datasets/SWE-bench/SWE-bench_Lite/tree/b0dde1093fe417d83b7184254edf8199c1f0dff5) 中另选两道题。不给模型任何测试代码、参考补丁或评分反馈。独立 test 继续封存。环境无 Docker，也没有可用容器服务或非特权用户命名空间，无法使用[官方 Docker 评分](https://www.swebench.com/SWE-bench/faq/)。此处报告本地预定位的单步编辑结果，不计作排行榜成绩，也没有评估全仓搜索能力。

| dev 实例 | 固定源码与预定位方法 | 测试文件 | 无修改对照 |
| --- | --- | --- | --- |
| pydicom__pydicom-1139 | [源码](https://github.com/pydicom/pydicom/blob/b9fb05c177b685bf683f7f57b2d57374eb7d882d/pydicom/valuerep.py#L750)，人工选择题中类的字符串方法 | test_valuerep.py | 3 失败，38 通过 |
| pydicom__pydicom-1694 | [源码](https://github.com/pydicom/pydicom/blob/f8cf45b6c121e5a4bf4a43f71aba3bc64af3db9c/pydicom/dataset.py#L2495)，使用题面报错行 | test_json.py | 1 失败，26 通过 |

同一模型的两组实验只改变提供的代码范围。受 [2026-06-25 的静态结构定位研究](https://arxiv.org/abs/2606.26979) 和 [Agentless 的定位与修复分离](https://github.com/OpenAutoCoder/Agentless) 启发，H2 用 Python AST 选取与定位行前后 12 行相交的完整方法，附上所属类声明。它检验缩短代码上下文能否节省输入并保持修复率。H0 沿用窗口前 180 行、后 60 行。两者使用相同的提示、模型调用次数和输出上限，每题一次贪心生成，最多 8192 输入、384 输出 token，种子 42。

| 组合 | 1139 | 1694 | 解决数 | 输入 / 输出 token 合计 |
| --- | --- | --- | ---: | ---: |
| M0H0 | 38/41 | 27/27 | 1/2 | 5514 / 397 |
| M1H0 | 38/41 | 27/27 | 1/2 | 5514 / 397 |
| M0H2 | 38/41 | 拒绝路径，26/27 | 0/2 | 2386 / 369 |
| M1H2 | 38/41 | 拒绝路径，26/27 | 0/2 | 2386 / 369 |

H2 减少约 57% 输入，但损失一题。1139 的 H0 补丁迭代了错误粒度的对象，H2 只改写字符串转换。1694 的 H2 输出沿用了报错文本的绝对路径，被工具拒绝。没有达到生成长度上限，未放宽工具的路径约束。相同环境下两种权重的候选 diff 一致。

复现时按[前次流程](edit-pilot.md)准备这两个源码目录，在生成命令后添加 `--pilot focus`。人工审查候选后按相同流程执行两个对应的测试文件。本组使用 Python 3.12.3、pytest 7.4.4，因 pytest 8 未触发旧版测试的 setup，额外产生两个环境错误。切换后无修改对照只剩官方指定失败项。判定要求对应文件的 41 项或 27 项全部通过。

## 无需运行生成代码的补充评估

采用微软 [CodeXGLUE Code Refinement Small](https://github.com/microsoft/CodeXGLUE/tree/ac74a62802a0dd159b3258c78a2df8ad36cdf2b9/Code-Code/code-refinement) 的 valid 前 16 条，完整验证集有 5835 条。与上面的仓库任务独立，不用于训练。此项比较直接输出的抽象 Java 方法，不评价工具使用。每批 4 条，种子 42，贪心解码，每条最多 160 个输出 token。生成器仅读 buggy 输入，结束后才由官方 evaluator.py 读取 fixed 参考文件。

| 权重 | 精确匹配 | 官方 BLEU | 输出 token |
| --- | ---: | ---: | ---: |
| 原模型 | 1/16 | 63.25 | 830 |
| 第 4 轮 | 1/16 | 63.78 | 841 |

两种权重仅有一条输出不同。不能据此认定整体修复能力提升。设置 CX 为上述固定提交的 Code-Code/code-refinement 目录，A4 为本地第 4 轮适配器目录。

```bash
python scripts/eval_refinement.py --model "$MODEL" --adapter "$A4" \
  --source "$CX/data/small/valid.buggy-fixed.buggy" --output results
head -n 16 "$CX/data/small/valid.buggy-fixed.fixed" > results/refs.txt
for arm in base adapter; do
  python "$CX/evaluator/evaluator.py" -ref results/refs.txt -pre "results/$arm.txt"
done
```

下一轮保持第 4 轮训练数据、初始化、步数、种子和验证题不变，仅用 `--learning-rate 1e-4` 检验更新幅度。若只改变预测分数而没有新增开发题成功，或原来通过的题目发生回退，继续保留原模型。独立测试前仍需冻结候选。
