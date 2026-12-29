# 成功轨迹预热和工具路径实验

## 从第 5 轮的失败出发

第 4、5 轮都从原始 Qwen3.5-4B 开始。提高十倍学习率后，固定训练样本的 69 个位置上，开启适配器时 logits 的平均绝对变化从 0.055 增至 0.320，最高分 token 变化仍为 0 个。禁用适配器恢复基线。按采样顺序对齐有 7/48 条输出变化，但两轮均只有 13 种不同的成功调用，覆盖相同的 10/12 题。每轮有六组全对，两组全错，只有四组能提供组内奖励差异。最长回复 117 token，训练没有截断。两个全错组中模型会改函数名，遗漏应修复的函数体。训练只要求一次编辑，无法教会模型跨文件检索或读取工具失败后的重试。

[SWE-smith 论文](https://arxiv.org/abs/2504.21798) 于 2025-04-30 首次公开。[官方实现](https://github.com/SWE-bench/SWE-Smith) 用真实项目的测试验证合成故障，提供代理轨迹用于微调。[FailForge](https://arxiv.org/abs/2608.08570) 于 2026-08-09 首次公开，通过失败反馈提炼技能，引导第二次尝试，在训练时移除引导。第 6 轮先检验更简单的成功轨迹筛选基线，仅使用第 4 轮已经采集的训练调用，没有合成故障或使用纠错提示。此方法不能为两道全错题提供正例。

## 冻结条件和结果

模型版本为 `851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a`。单卡 RTX 4090 D，BF16 LoRA，秩 16，种子 42。每轮 GRPO 12 步，每组同一题采样 4 次，每条最多 160 token，合计上限 7680。开发题用贪心解码。表中成功数按采样计，开发成绩按题计。

| 轮次 | 初始学习率 | 成功采样 | 有奖励差异 | 生成 token | 本地开发 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 4 | 1e-5 | 33/48 | 4/12 | 3916 | 3/4 |
| 5 | 1e-4 | 34/48 | 4/12 | 3836 | 3/4 |
| 6，预热后 | 1e-5 | 32/48 | 4/12 | 3950 | 3/4 |

第 6 轮额外开销为 10 步 AdamW、5562 个输入及回复 token，其中 813 个回复及 EOS token 参与监督。复用第 4 轮样本还依赖此前的采样成本。先按训练文件名匹配，重新应用成功调用并逐字比较结果，按字符数取每题最短的一条，等长取首条。仅优化 LoRA，学习率 1e-5，梯度范数上限 1，权重衰减 0。预热后另存权重，再以新的优化器开始 GRPO。10 步梯度均非零，GRPO 后的 LoRA B 矩阵相对预热权重也有变化。第 6 轮峰值分配 16.95 GiB。三轮在原有四题上与原模型逐字相同，均未晋级。

[CodeXGLUE Small](https://github.com/microsoft/CodeXGLUE/tree/ac74a62802a0dd159b3258c78a2df8ad36cdf2b9/Code-Code/code-refinement) 使用官方评估脚本。第 5 轮复核 valid 第 1–16 行，原模型与第 5 轮均命中 1/16，只有一条输出改变。第 6 轮预先另选 valid 第 17–80 行，三个权重均仅命中同一条。下表是新增开发子集结果，不能外推到全量或仓库修复。输入仅为 Java 方法，故不使用编辑工具。全部生成完成后再评分，独立 test 保持封存。

| 权重 | 精确匹配 | BLEU | 相对原模型变化条数 | 输出 token |
| --- | ---: | ---: | ---: | ---: |
| 原模型 | 1/64 | 73.19 | 0 | 3147 |
| 第 4 轮 | 1/64 | 73.08 | 2 | 3149 |
| 第 6 轮 | 1/64 | 72.98 | 4 | 3141 |

## 复现

沿用[第 4 轮环境](edit-pilot-focus.md)。DATA 指向原 12 题训练和 4 题开发目录，R4 指向第 4 轮输出，MODEL 指向模型，CX 指向上述提交的 Code-Code/code-refinement。只允许使用可信的同一训练集采样文件，勿传入开发或测试数据。核对 SHA-256 后运行。

| 文件 | SHA-256 |
| --- | --- |
| train.jsonl | `ee386e9aad21395ad67e3ebe9bfb48c4938867abeaa3ad2109b623c0531df10a` |
| eval.jsonl | `837b71e591fce462babca5ebef580503295d118f759eb3b3485f653161567305` |
| 第 4 轮 samples.jsonl | `405b6fecdac8a78247ccdd1ce47bf0ed2e36218c947e71ac483ca7fd98587a1d` |
| 新增本地开发 extended.jsonl | `70d8e1985010385349d2589a2699f29959289923b4752f2d94b77bb319469043` |

```bash
python -m mewcode.training.grpo --model-dir "$MODEL" --data "$DATA" \
  --steps 12 --generations 4 --max-tokens 160 --seed 42 --learning-rate 1e-5 \
  --warm-start-samples "$R4/samples.jsonl" --output round-06
python scripts/eval_refinement.py --model "$MODEL" --control "$R4/adapter" \
  --adapter round-06/adapter --source "$CX/data/small/valid.buggy-fixed.buggy" \
  --start 17 --count 64 --output transfer
sed -n '17,80p' "$CX/data/small/valid.buggy-fixed.fixed" > transfer/refs.txt
for arm in base control adapter; do
  python "$CX/evaluator/evaluator.py" -ref transfer/refs.txt -pre "transfer/$arm.txt"
done
```

## 工具路径假设

[上次预定位实验](edit-pilot-focus.md)中，模型照抄了异常栈里的绝对路径。本轮只在 edit_file 工具的 path 属性中通过 enum 列出已读取文件名。模型仍可输出任意内容，验证器继续拒绝不符路径。H0 为原窗口，H3 为同窗口加 enum。H2 为短窗口，H2P 仅在 H2 上加相同的 enum。M0 为原模型，M1 为第 6 轮。

本地额外冻结 16 道编辑题，每题比较原始题面和附加绝对路径异常栈的题面，同题两次观察按配对处理。训练及原开发文件名与源文本均排除。四组 M0H0、M1H0、M0H3、M1H3 外加第 4 轮的 H0、H3 对照。每批 4 条，每条最多 160 个输出 token。只在路径错误减少、成功题增加且干净题无回退时考虑采用。数据、采样、候选和权重均留在本机。

SWE-bench Lite 仍使用上次固定的 pydicom 1139、1694 两道开发题，输入上限 8192，输出上限 384，单次贪心调用。SWE 指向上次本地的源码和 dev.parquet 目录。生成程序不运行候选代码。没有 Docker 隔离环境，候选可应用也不能计为正式通过。

```bash
python scripts/eval_edit_paths.py --data "$DATA" --dev extended.jsonl --model "$MODEL" \
  --control "$R4/adapter" --adapter round-06/adapter --output paired
python scripts/eval_edit_pilot.py --pilot path --root "$SWE" --model "$MODEL" \
  --adapter round-06/adapter --output localized
```

## 预定位结果

按相同开发任务、源文件 SHA-256、补丁 SHA-256 和调用状态逐项核对，16 个结果都能复用[上一轮](edit-pilot-focus.md)对应的本地 pytest 记录。复核了各测试日志中的通过数，本轮没有重新执行生成的代码。1139 始终只通过 38/41。1694 在 H2 中路径错误，仅通过 26/27，其余设置通过 27/27。

| 上下文与路径设置 | M0 成功 | M1 成功 | 两题输入 token | 输出 token，M0 / M1 |
| --- | ---: | ---: | ---: | ---: |
| H0 | 1/2 | 1/2 | 5514 | 397 / 397 |
| H3 | 1/2 | 1/2 | 5532 | 397 / 377 |
| H2 | 0/2 | 0/2 | 2386 | 369 / 369 |
| H2P | 1/2 | 1/2 | 2404 | 397 / 397 |

限定路径只修复了短窗口中已知的一次回退，未超过原窗口基线。两种模型下结论相同。该机制仍限于开发实验。后续优先采集独立训练任务上可验证的工具失败和纠正轨迹，先检查能否为全错组带来新成功样本，再决定是否扩大训练。任何开发题的答案或评分都不得回流到训练中。
