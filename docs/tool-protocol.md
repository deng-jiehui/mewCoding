# 串行编辑协议与第 8 轮迁移检查

## 失败发生在哪一层

Qwen3.5-4B 固定在 `851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a`。本地模板接受多条 assistant.tool_calls，参数为对象，工具结果用 tool 角色。模板把调用渲染为带换行的 XML，关闭标签是单个 token 248059，EOS 为 248046。生产 OpenAI 适配层传递的是带 ID 和 JSON 字符串参数的调用列表，写操作依次执行，逐项经过工具和权限检查。实验的串行编辑器只接收一条完整调用，历史默认使用助手原文和用户角色的反馈。生产循环没有本实验的跨调用事务保证。本次未改生产协议。

较早的 16 题训练采样中有 17 次单调用、15 次 DONE。重试中有 97 次单调用和 83 次 DONE。两者都没有双调用。为复现问题另建 12 个训练工作区，包含 8 道跨文件、4 道单文件题。按 ID、问题、文件路径和内容与开发组去重。评分检查所有文件的受限函数行为，不执行生成代码。任务只覆盖简单算术和比较，部分文件同名。训练没有使用开发集或 BFCL 的答案、失败或评分反馈。

## 先固定模型

四种条件都用同一 edit_file schema，初始工作区，最多两轮，每轮 160 个新 token，上下文 2048，BF16 贪心解码，种子 42，批量 4。只评最终状态，无需额外 DONE。临时目录内只给当前文件读取与编辑权限，失败不放宽权限。历史双调用测试逐项校验，第二项被拒则丢弃全部暂存结果。四种新旧条件都拒绝整条双调用，解析仅用于归因和构造历史。

- H0 保留原反馈。未生成 EOS 的回复标为截断，禁止执行。
- HE 复用 H0 首轮，拒绝时说明原因与剩余次数。
- HN 在 HE 基础上把可解析调用和逐项结果交给原生模板。无法解析时沿用 HE。
- HC 只在 H0 解码时遇到完整关闭标签后强制下一 token 为 EOS。没有截取已生成的多条调用，解析、路径和权限检查照常执行。只有明确要求每轮一个调用的接口适用。

| 原模型 | 训练通过 | 开发通过 | 开发双调用 / 截断 / 其他格式错误 | 开发输入 / 输出 token |
| --- | --- | --- | --- | --- |
| H0 | 4/12 | 7/16 | 13 / 3 / 0 | 18587 / 3046 |
| HE | 4/12 | 7/16 | 6 / 3 / 0 | 18737 / 2523 |
| HN | 4/12 | 7/16 | 6 / 3 / 0 | 19023 / 2523 |
| HC | 8/12 | 13/16 | 0 / 0 / 0 | 18324 / 1817 |

开发组沿用[观察实验](edit-observation.md)冻结的 16 题，共 32 条回复。首轮被拒后，只剩一次单文件编辑，纠正格式也无法完成两个文件。第 7 轮替换组和对照组分别由 7、6 题增到 13、12 题，三个模型均只恢复相同的 6 道跨文件题。共享前缀按每组独立运行时的逻辑 token 核算。

## 第 8 轮

4 道训练题的 HC 首次编辑逐字匹配 H0 失败回复中第一条完整调用，两次合法调用编辑不同文件且最终检查通过。混入 4 道 H0 已成功的单文件题。仅用这 8 条两轮轨迹，以 H0 的提示和原反馈做一遍回复掩码监督微调，16 步、913 个监督 token。原模型上新建 BF16 LoRA，秩 16，alpha 32，AdamW 学习率 1e-5，权重衰减 0，梯度裁剪 1。没有附加 GRPO 或重试。

| 冻结开发组 | 单文件 | 双文件 | 总通过 | 输出 token |
| --- | --- | --- | --- | --- |
| 原模型 H0 | 7/8 | 0/8 | 7/16 | 3046 |
| 原模型 HC | 7/8 | 6/8 | 13/16 | 1817 |
| 第 8 轮 H0 | 7/8 | 6/8 | 13/16 | 1817 |
| 第 8 轮 HC | 7/8 | 6/8 | 13/16 | 1817 |

后三组逐条回复相同。撤销解码限制后有局部迁移，联合条件没有额外收益。剩余两道跨文件题都误改备份目录，一道单文件题把目标偏移量当成增量。没有等量替换对照区分保留样本和纠正样本的贡献。该开发组已用于机制选择，不能用于独立泛化结论。

## 公开调用任务回归

[BFCL V4 数据与评分器](https://github.com/ShishirPatil/gorilla/tree/6ea57973c7a6097fd7c5915698c54c17c5b1b6c8/berkeley-function-call-leaderboard/bfcl_eval)固定在 6ea5797。取非实时 simple_python 和 parallel 各 ID 0 至 15。各一次、上限 160 token，原生模板和本地严格 XML 解析，不执行工具。输入和答案分别校验哈希，离线使用上游 Python AST 检查器，Git blob 为 160fd75cfc8b2b7ef9f83a244f81da0fe0244e39。只加载 Python 路径，注册 local 且 underscore_to_dot=False，未加载的 Java 和 JS 转换函数若触发则报错。本地解析、固定抽样和预算不同于全量排行榜。

| 模型 | 普通解码单调用 | 普通解码并行 | 强制单调用后的单调用 | 强制单调用后的并行 |
| --- | --- | --- | --- | --- |
| 原模型 | 14/16 | 9/16 | 14/16 | 0/16 |
| 第 8 轮 | 14/16 | 8/16 | 14/16 | 0/16 |

普通解码中 parallel_10 从 79 token 两次调用变为 160 token 截断。该组并行总截断从 3 次增至 4 次。强制单调用破坏了允许多个操作的接口，不能全局开启。扩展复核预先固定为两个类别各 ID 16 至 47，只比较普通解码。两个子集都仅供开发评测。

扩展组两个模型逐题通过情况一致，各通过单调用 28/32、并行 19/32。普通解码合并两个切片，单调用均为 42/48，并行从 28/48 到 27/48，只有 1 道回退。样本不足以断言系统性损害或普遍提升。按预设的零回退门槛，保留原模型，第 8 轮仅作研究候选。下一步用训练专用的串行与并行配对任务，验证能否按接口要求控制调用数，同时避免改动无关文件。独立评测继续封存。

## 参考与复现

- [TSCG](https://arxiv.org/abs/2605.04107) 于 2026-05-04 提出确定性工具描述编译，[实现](https://github.com/SKZL-AI/tscg)在 API 边界转换表示。本实验只有一个工具，保留原 schema，单独比较历史和生成边界。
- [Co-Harness v2](https://arxiv.org/abs/2607.22688v2) 于 2026-12-14 修订，从失败找局部修改、验证后筛选新轨迹再训练。这里只验证一次这样的迁移。[Self-HPO](https://arxiv.org/abs/2610.22791) 于 2026-10-16 提出策略自提候选并在选中环境下做强化学习。本次没有复现其自提候选和强化学习。
- [SWE-bench 官方评测](https://www.swebench.com/SWE-bench/guides/evaluation/)依赖隔离容器。本机没有可用 Docker，既有预定位结果不计正式分数，独立最终集继续封存。

本地训练工作区 SHA-256 为 `ffb6c0a93f931c15cf2ae7a4976da8cefafd611bc15b82d40df58d9fa96ea422`，开发组为 `55c550557685b073310a67b78ccb16fddb6ba27d9f9a70c0b0e6a8b39c663f45`。原始数据、检查点和输出未提交。按[训练环境](training.md)准备本地模型和数据，使用新的输出目录。下列命令中的 M1 指第 8 轮。

```bash
python -m scripts.eval_protocol --model "$MODEL" --cases "$TRAIN" --split train --output collection
python -m scripts.audit_protocol --cases "$TRAIN" --split train --results collection
python -m scripts.train_protocol --model "$MODEL" --train "$TRAIN" --collection collection --output r8
python -m scripts.eval_protocol --model "$MODEL" --cases "$DEV" --split dev --adapter r8/adapter --serial-pair --output panel
python -m scripts.audit_protocol --cases "$DEV" --split dev --serial-pair --results panel
python -m scripts.eval_bfcl_protocol --model "$MODEL" --data "$INPUTS" --output predictions
python -m scripts.score_bfcl_protocol --data "$INPUTS" --answers "$REFERENCES" --predictions predictions --model-name local
```

BFCL 两个目录各含 simple_python.jsonl 与 parallel.jsonl，保留上游切片原行。评分进程需单独提供对应版本的 bfcl_eval，并注册上述模型名。评适配器时生成命令增加 `--adapter r8/adapter`，使用新目录。扩展切片生成与评分都加 `--extension`。不要将答案目录传入训练或生成。
