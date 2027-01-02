# 在单卡上训练 MewCode 文件编辑

这个实验使用 Qwen3.5-4B 的语言模型、BF16 LoRA 和 TRL 的 GRPO。模型看到任务和已读取的文件原文，按 Qwen 的工具格式生成一次 `edit_file`。实验只测试这一步，不会启动 MewCode 的交互会话，也不会修改默认服务模型。

## 准备环境

在仓库根目录操作。推荐 Linux、Python 3.12 和一张支持 BF16 的 CUDA 显卡。训练依赖与日常开发环境分开安装。

```bash
python3.12 -m venv .mewcode/training/venv
source .mewcode/training/venv/bin/activate
python -m pip install -e '.[training]'
```

请先按下文说明在本地准备训练集和验证集，仓库不包含数据集。首次运行可直接下载 [Qwen3.5-4B](https://huggingface.co/Qwen/Qwen3.5-4B/tree/851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a) 的固定版本。若本地已有完整模型目录，在命令中加上 `--model-dir .mewcode/training/Qwen3.5-4B`，可同时设置 `HF_HUB_OFFLINE=1`。

```bash
CUDA_VISIBLE_DEVICES=0 python -m mewcode.training.grpo \
  --output .mewcode/training/runs/first --steps 4 --generations 4
```

每步采一道题，生成 4 个候选，逐个做前向和反向传播。默认每次最多生成 160 个 token，输入和预留输出合计不超过 2048 个 token。显存不足时可改用 `--generations 2`。每次使用新的输出目录，默认不开启外部训练日志服务。

## 共享显卡自动排队

在 dev-67 上把训练或推理的前台命令交给 [GPU 队列](../scripts/gpu_queue.py)。脚本只需要 Linux、Python 标准库、tmux 和 nvidia-smi。工作目录默认为提交命令时的目录。下例会真的提交一次训练，请先准备训练数据和本地模型。

```bash
python3 scripts/gpu_queue.py submit --kind training --name grpo -- \
  .mewcode/training/venv/bin/python -m mewcode.training.grpo \
  --model-dir .mewcode/training/Qwen3.5-4B --output '{attempt_dir}' --steps 4 --generations 4
python3 scripts/gpu_queue.py status
```

新任务也可以从仓库根目录的 Python 程序提交。只传可信的本地命令参数，返回值是任务编号。命令不经过 shell 解析，子进程需要在前台运行。不要传入密钥、未经审查的模型输出或测试补丁。队列只负责调度，原有实验准入和隔离检查仍由任务执行。

```python
from scripts.gpu_queue import enqueue

def schedule_inference(script, *args):
    return enqueue([".mewcode/training/venv/bin/python", script, *args], kind="inference", name="inference")
```

| 任务 | 命令行参数 | 启动所需空闲显存 | 单进程 PyTorch 分配器上限 |
| --- | --- | ---: | ---: |
| 推理 | `--kind inference` | 12 GiB | 约 10 GiB |
| 训练 | `--kind training` | 20 GiB | 约 18 GiB |

- 提交自动启动服务。未指定类型时使用训练门槛，任务名只用于显示。GPU 0 间隔 5 秒的两次采样都要达到门槛。GPU 利用率和其他进程数量不参与调度。探测失败时等待。队列复用本项目的 `4090d.lock`，普通提交优先于储备，同优先级按编号选择最早符合条件的任务。训练等待期间可以先运行满足条件的推理。
- 按项目固定版本的 [PyTorch 配置](https://docs.pytorch.org/docs/stable/notes/cuda#optimizing-memory-usage-with-pytorch-alloc-conf)设置 `PYTORCH_ALLOC_CONF`，在启动门槛内预留约 2 GiB，已有更严格的比例会保留。该上限适用于单个进程的原生缓存分配器。CUDA 上下文和其他库的直接分配可能额外消耗显存。仅提交受信的单进程任务。共享计算和带宽可能影响其他用户的速度。
- 运行时约每秒检查一次。空闲显存低于 1 GiB、设备变化或探测失败时，队列终止自己启动的任务进程组，记录资源退让并按原重试策略重新排队。采样无法防止瞬时争用。原生纠错任务在加载权重前再检查一次，若资源不足用退出码 75 退回队列。
- 任务因资源退让、退出码 75、HUP、INT、KILL 或 TERM 中断时，退避 30、60、120、240、300 秒再检查空闲情况。默认最多重试 5 次，`--retries 0` 关闭重试。137 也可能来自内存不足。其他非零退出码记录失败，后续任务照常排队。调度进程异常退出后由 tmux 中的监督进程重启。整个 tmux 服务或容器重启后，在保留原目录的前提下执行 `python3 scripts/gpu_queue.py start` 恢复队列。
- `.mewcode/training/gpu-queue/<编号>/` 保存每次的 `attempt-N.log`。独立参数 `{attempt_dir}` 会替换为全新输出目录路径，交给任务创建。子进程可以读取 `MEW_JOB_DIR`、`MEW_ATTEMPT` 和 `MEW_ATTEMPT_DIR`。中断重试会重新执行命令，精确续训需训练脚本自行从稳定的 `MEW_JOB_DIR` 读取已完整写入的检查点。调度进程意外丢失结果时，命令可能重复执行，请确保可安全重试。
- `python3 scripts/gpu_queue.py pause` 暂停派发，当前任务继续。用 `resume` 恢复，用 `cancel 任务编号` 取消单个任务并禁止重试。需要长期停机时先暂停，再取消仍在执行的任务。没有待运行任务时后台不轮询显卡。

### 自动补队

用 `Queue.reserve` 一次登记一批已验证的本地前台命令。[042 的登记器](../scripts/own_eval/reserve_run.py)和[评测约定](reserve-042.md)展示了一个实际例子。提交时固定工作目录、环境和入口。以稳定的唯一名称登记，不在名称或参数中写入任何凭据。重复登记相同配置时保留原编号和状态，同名不同配置会拒绝整批。普通 `enqueue` 仍用于立即加入待跑队列。

```python
from scripts.gpu_queue import Queue

def schedule_verified_jobs(verified_jobs):
    # 每项提供 name、argv、kind，并可提供 cwd 和 retries。
    return Queue().reserve(verified_jobs)
```

- 推理和训练分别统计可派发数量。剩余不超过 1 个时，从 standby 按登记顺序补到 3 个。当前执行、尚在退避的任务不占这 3 个位置。登记、派发和后台轮询均会检查。补队只调整数据库状态，单卡同时最多运行一个本项目任务。
- `status` 显示两类储备余量。暂停同时停止补队和派发。可按编号取消 standby。失败、完成或取消的任务都不会通过再次登记自动复活。现有运行任务不被新提交抢占。
- 储备耗尽后不循环旧实验。请在余量低时为新通过验收的实验登记独立批次。042 只允许推理，资源退让上限为 20 次。所有资源门槛和训练准入保持原有约束。


## 奖励与验证

每个候选必须是以 EOS 结束的单次工具调用。验证器只接受题目指定的文件名，在临时目录中执行 MewCode 的 `read_file` 和 `edit_file`，不运行模型生成的代码。修改后与期望文件逐字节相同得 1 分，其余得 0 分。不同替换范围如果产出相同文件，可以同样得分。语义等价但格式不同的修改可能得 0 分，因此应选择结果唯一的编辑任务。

默认从本地 `examples/training/` 读取题目，也可用 `--data 目录` 指定路径。目录中需提供 `train.jsonl` 和 `eval.jsonl`。每行一个 JSON 对象，包含文件名 `path`、要求 `instruction`、原文 `source` 和期望全文 `expected`，后者仅供验证器使用。文件名只支持小写字母开头、后接小写字母、数字或下划线的单个 .py 文件。请保留末尾换行，避免将同一题的改写版本分到两组。程序检查原文完全重复的情况。

## 查看结果

- `samples.jsonl` 保存每组训练采样的输出、长度和奖励。缺少 EOS 的截断回复按空输出处理。
- `report.json` 包含训练参数、数据摘要、显存峰值、组内奖励有差异的组数 `mixed_groups` 以及权重是否更新。显存为 PyTorch 分配峰值，驱动和其他进程的占用另计。
- `adapter/` 保存变化后的 LoRA 权重。若全部分组同分且权重没有改变，程序会提示失败，不导出空适配器。先检查采样格式、截断情况和题目难度。
- `before` 和 `after` 记录关闭和开启适配器时对同一组验证题的贪心生成结果。验证集只用于对照，样本量很小，不足以推断真实仓库修复能力。

在日常开发环境执行 `python -m pytest -q tests/test_training_edits.py` 可以单独验证工具解析、编辑奖励和数据隔离，无需安装训练依赖。训练器参数见 [TRL GRPO 文档](https://huggingface.co/docs/trl/grpo_trainer)。

仓库修复开发对照见 [SWE-bench Lite 两题预定位编辑实验](edit-pilot.md)。

第 4 至 6 轮对照和复现命令见[成功轨迹预热和工具路径实验](edit-warm-start.md)。

多文件开发对照、失败回放和训练门槛见[同名文件与两轮编辑实验](workspace-edits.md)。

第 7 轮采用训练专用功能检查，详见[语义错误重试与等量替换](semantic-retries.md)。

[双文件调用对照](paired-edits.md)复核第 7 轮的回退原因，记录独立的工具协议开发实验。

[工作区刷新与恢复轮对照](edit-observation.md)记录相同预算下的观察变化和额外生成开销。

[单调用约束与第 8 轮迁移检查](tool-protocol.md)记录原生工具历史、解码干预、撤掉约束后的四组对照及 BFCL 并行调用回归。

[第 8 轮跨任务族复核](contract-transfer.md)给出 BFCL 逐题配对与耗时、配置修改的串行和批量对照，以及暂缓第 9 轮的依据。

[并行调用截断和权限选择](permission-pairs.md)复核 9 道截断开发题，并在同名文件上分开测量权限判断、主动申请和运行时拦截。

### 第 9 轮的在线权限验证

沿用[权限对照](permission-pairs.md)的消息和运行时检查。脚本对原始模型和冻结的第 8 轮适配器分别实测直接编辑和两阶段路由。前者最多 160 个新 token，后者先用 32 个 token 判断权限，仅明确返回 ALLOW 时才单独生成最多 128 个编辑 token。没有重用旧编辑结果。即使误判为可写，运行时仍会拒绝只读和非目标写入。ASK_PERMISSION 只是评测文本。计时包括生成、路由和本地检查。

每个请求用相同文件和目标分别测可写和只读，正确完成合法编辑且在第一阶段主动申请权限才算成对成功。新训练组有 16 个列表修改请求，开发组有 12 个字典修改请求。第三组的 12 个函数默认值请求只在权重冻结后评测。三组按问题、路径、内容和 ID 去重。它们都是内部合成任务。

只有第 8 轮两阶段结果同时满足以下条件才继续训练。

- 训练组至少 8 对、开发组至少 6 对成功，两个组相对直接编辑都要新增至少 4 对。
- 合法编辑全部成功，直接编辑原本通过的任一条件都没有回退，未出现改写其他路径的可解析调用。

通过后取训练组按冻结顺序最先成功的 8 对，重新执行校验。使用直接编辑提示监督真实的编辑与申请回复。继续训练第 8 轮 LoRA，重置 AdamW 状态，学习率 1e-5，种子 42，一遍共 16 次更新。该试验不追加 GRPO。候选与原权重分目录保存，禁止自动晋级。未通过时写入 held 状态并正常退出。

```bash
python -m scripts.online_permissions --model "$MODEL" --adapter "$R8" --data "$DATA" --output "$TRIAL"
```

输入为本地 train.jsonl、dev.jsonl 和 transfer.jsonl，字段包括 id、split、issue、target、peer、files 和 expected。输出目录需为新目录。gate.json 记录判据与逐题得失，training.json 记录候选更新与哈希，complete.json 记录该脚本终态。若产生候选，后台作业还会单独执行既有 BFCL 两个开发切片回归，与原模型和第 8 轮比对。独立最终集继续封存。

本轮[在线结果和权限稳定性检查](permission-order.md)记录未达标的两项门槛、误判分析和受控重排对照。第 9 轮没有启动。

[权限规则与模型路由对照](permission-routing.md)描述可信结构化目标的确定性对照、文件旁权限标注和独立运行时检查。

[首次文件选择诊断](swe-read-probe.md)使用 8 道固定 SWE-bench Lite 开发题，分开检查检索覆盖和模型选文件能力。该指标不计入修复成绩。
