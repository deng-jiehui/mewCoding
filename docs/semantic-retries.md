# 第 7 轮 · 语义错误重试与等量替换

## 研究问题

[FailForge v2](https://arxiv.org/html/2608.08570v2) 于 2026-12-25 修订。作者先用五次采样筛出全错任务，再给各组五次额外机会，每题最多保留一次成功。论文中逐题提示恢复了更多训练题，但用程序性技能重试并在监督前移除技能，得到的 4B 学生在无提示评测中更好。作者用 Kimi-K2.6 教师、GPT-5.4 泄漏筛查和全参数训练。本实验使用本地 Qwen3.5-4B 自采样、固定通用指导与 LoRA，仅检验其中两个问题。功能反馈能否多恢复任务？替换一条训练样本能否改善无提示表现？

## 训练组重试

[上轮](workspace-edits.md)的原始模型在 16 道训练题上贪心运行一次，工具接受了修改，但 3 道题未通过行为检查。固定使用 train-09、10、15。每题仅有一次初始失败记录，不能称为五次全错。新探针根据训练任务要求另写，输入与原评分检查分离。对错误输出重新执行目标行为和回归检查，只暴露失败类别，不传递数值、文件名、期望输出或补丁。所有尝试从原始文件重新开始。训练审计拒绝开发集、哈希不符及错序的记录。

三种条件分别为原始重采样、只给失败类别、类别加统一纠正步骤。步骤要求先核对最终行为，手算示例，区分目标值与增量并限制编辑范围。各组种子 701–705，温度 0.8，top-p 0.95，每次最多两轮，每轮 160 个输出 token，上下文上限 2048。每个条件 15 次尝试，实际均为 30 轮且无截断。成功需要通过全部训练行为检查与独立探针。仍使用受限 AST 验证，不执行生成的代码。

| 采样模型 | 条件 | 通过次数 | 不同题目 | 行为失败 / 回归失败 | 输入 / 输出 token |
| --- | --- | ---: | ---: | ---: | ---: |
| 原始 | 无指导 | 2/15 | 1/3 | 10 / 3 | 17990 / 1395 |
| 原始 | 反馈 | 7/15 | 2/3 | 8 / 0 | 18408 / 1168 |
| 原始 | 反馈加步骤 | 4/15 | 1/3 | 11 / 0 | 19522 / 1172 |
| 第 6 轮 | 无指导 | 2/15 | 1/3 | 10 / 3 | 17990 / 1395 |
| 第 6 轮 | 反馈 | 6/15 | 2/3 | 8 / 1 | 18408 / 1243 |
| 第 6 轮 | 反馈加步骤 | 5/15 | 1/3 | 10 / 0 | 19520 / 1170 |

两份权重下无指导均恢复 train-15。单独反馈额外恢复 train-10。附加步骤未多恢复题目。train-09 始终未通过。重复采样不是独立题目，不能把次数差当作泛化证据。

## 等量替换

只采用原模型的样本。保留原先 13 道已验证成功题的首个直接调用。对照末条使用无指导恢复的 train-15，替换组改用单独反馈恢复的 train-10。按种子顺序每题仅取首个合格调用，拒绝截断、工具拒绝及依赖多次修改的轨迹。用原始输入重新构造上下文，剥离诊断和指导，仅监督一次工具回复和 EOS。两组各 14 条，共 1057 与 1054 个监督 token。更换题目也改变了训练内容，无法据此隔离指导措辞的作用。

原始 Qwen3.5-4B，版本 `851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a`，BF16，LoRA 秩 16，alpha 32。种子 42，AdamW 学习率 1e-5，单遍监督，不追加 GRPO。首次分别训练两份适配器时，相同种子的前 13 步仍出现梯度差异。保留以下初步结果供核验。正式配对脚本只训练一次公共前缀，恢复同一份参数、AdamW 状态及随机状态后分别做最后一步，另存检查点。此操作无法消除最后一步本身的数值噪声。

| 分进程初测 | 原工具 H0 | 枚举 H1 | H0 双文件 | H0 输入 / 输出 token |
| --- | ---: | ---: | ---: | ---: |
| 原始模型 M0 | 10/16 | 10/16 | 2/4 | 20245 / 1956 |
| 对照 MC | 11/16 | 10/16 | 3/4 | 20175 / 1701 |
| 替换 M1 | 12/16 | 10/16 | 4/4 | 20107 / 1628 |

这批是复用的开发回归题。H0 的差异集中在双文件题，H1 下消失。不能据此晋级。另选此前未参与训练或上述开发的两个仓库，使用 [SWE-bench Lite 固定版](https://huggingface.co/datasets/SWE-bench/SWE-bench_Lite/tree/b0dde1093fe417d83b7184254edf8199c1f0dff5) dev 的 [pvlib-python-1154](https://github.com/pvlib/pvlib-python/blob/0b8f24c265d76320067a5ee908a57d475cd1bb24/pvlib/irradiance.py#L889) 和 [astroid-1268](https://github.com/pylint-dev/astroid/blob/ce5cbce5ba11cdc2f8139ade66feea1e181a7944/astroid/nodes/as_string.py#L56)。按公开问题中的表达式或调用栈预定位，单轮贪心最多 384 token，比较 H0 和单文件路径枚举 H3，不附训练提示。生成阶段只读取公开问题和对应版本源文件。缺少 Docker 隔离环境，不执行仓库补丁，不报告官方解决率。独立 test 继续封存。

## 复核

本地保留任务、探针、采样、权重及日志。输入 train.jsonl 与上轮一致，原始采样 SHA-256 为 `58209664dd5a352afd466acb5624a0c497d30cbd6aee64f651acc8018e8aaa45`。探针文件以 train_sha256 标记来源，在 cases 下按题目 ID 分组，goal 和 keep 分别映射目标和回归文件至与训练检查相同结构的独立检查。每个输出目录需为新目录。下例在仓库根目录执行，DATA 为本轮输入目录，DEV 为上轮开发文件，A6 为第 6 轮适配器，SWE 为预定位实验的本地源文件根目录。

```bash
inputs=(--train "$DATA/train.jsonl" --source "$DATA/original.json" --probes "$DATA/probes.json")
python -m scripts.retry_workspace "${inputs[@]}" --model "$MODEL" --adapter "$A6" --output retry
python -m scripts.audit_retries "${inputs[@]}" --results retry --output audit
python -m scripts.train_retry_pair "${inputs[@]}" --results retry --model "$MODEL" --output matched
models=(--model "$MODEL" --adapter matched/replacement/adapter --control matched/control/adapter)
python -m scripts.eval_workspace "${models[@]}" --cases "$DEV" --output regression
python -m scripts.audit_workspace --train "$DATA/train.jsonl" --dev "$DEV" --panel regression
python -m scripts.eval_edit_pilot "${models[@]}" --pilot transfer --root "$SWE" --output localized
```
