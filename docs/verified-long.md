# SWE-bench Verified 超过四小时的任务

在[固定版本数据集](https://huggingface.co/datasets/princeton-nlp/SWE-bench_Verified/tree/c104f840cc67f8b6eec6f759ebc8b2693d585d4a)的 500 道题里，`difficulty` 标为 `>4 hours` 的三道题全部纳入。时间是数据集对人工修复难度的标注。每题只计一次，不能把近千个相关测试当作近千道独立题目。

| 原仓库与基准提交 | 任务 | 运行时 | 目标失败 | 需保留 | 公开旧测试 |
| --- | --- | --- | ---: | ---: | ---: |
| [xarray](https://github.com/pydata/xarray/tree/45c0a114e2b7b27b83c9618bc05b36afac82183c) | `pydata__xarray-6992` 索引与坐标一致性 | Python 3.10 | 12 | 945 | 944 |
| [Sphinx](https://github.com/sphinx-doc/sphinx/tree/2e506c5ab457cba743bb47eb5b8c8eb9dd51d23d) | `sphinx-doc__sphinx-7590` C++ 自定义字面量 | Python 3.9 | 1 | 24 | 24 |
| [SymPy](https://github.com/sympy/sympy/tree/7b127bdf71a36d85216315f80c1b54d22b060818) | `sympy__sympy-13878` 概率分布累积分布函数 | Python 3.9 | 1 | 19 | 19 |

[官方评测流程](https://www.swebench.com/SWE-bench/guides/evaluation/)与本地执行器有差异。本地以原仓库指定提交、发布的测试补丁和指定的两份测试 ID 列表为准。使用自己构建的 Linux x86-64 容器和 pytest 插件，没有运行官方镜像。Sphinx 和 SymPy 仅各有一个目标失败，测试通过不能证明说明中的每个功能都已完成。另保留预测补丁用于人工复核或官方复判。

## 判断标准

- 校准时，原版必须复现全部目标失败并保留全部旧检查。参考补丁须在相同镜像内通过全部检查。还要求不带测试补丁的公开测试通过。不能将校准得分列为模型成绩。
- 受测模型默认用本机推理端点。它只看到原始问题和仓库中的源码、说明与配置，只能改对应源码包内已有的 Python 实现。测试文件只读，唯一允许的命令 `check` 运行原始回归，不包含测试补丁。模型运行中的检查和最终评分均在新建的非 root、禁网、只读根文件系统的容器内执行，不挂载宿主目录。
- 在独立评分阶段加入测试补丁，按完整测试标识记录 setup、call、teardown 三个结果。任何缺失、跳过、异常或重复记录均不计为通过。xarray 三个参数化名称在发布数据里截于空格，在[精确映射表](../src/mewcode/evaluation/verified/pytest_results.py)逐条补全。另一个旧行为检查 `test_set_index_deindexed_coords` 仅在测试补丁里出现，最终验收仍保留这项。
- 固定扩展实例测试进程的 `PYTHONHASHSEED=0`，容器限时 300 秒。旧版 SymPy 还会独立随机初始化符号编号，实测原版积分耗时波动较大。SymPy 每条测试调用统一限时 60 秒，超时记录在 `timed_out` 中并计为失败，后续用例继续。`failed_tests` 列出全部未通过项，`invalid_tests` 单列跳过、阶段缺失等异常。
- 校准原版时，只有目标超时且旧检查全过、没有缺失或无效项时才重试，最多四次，保留 `timeout_attempts`。仅当目标真实执行失败时才接受校准。模型补丁评分不重试。复判严格比较失败项和超时标记，耗时波动若改变失败类型也会显示不一致。

## 准备和复测

先按[评测说明](long-horizon-evaluation.md)准备 `$run`、`$cfg` 和本地模型。使用本机模型时，下载数据、镜像和依赖需要外网。依赖锁包含 27 个 Python 3.9 轮子、186 个 Conda 包和一个离线安装器，均按 [SHA-256 清单](../src/mewcode/evaluation/verified/long-dependencies.json)验证。数据下载、基础镜像、构建缓存和解包额外占用磁盘。构建上下文只包含清单里的包和固定脚本。

```powershell
$data = Join-Path $run "verified-long"
$packages = Join-Path $run "packages"
uv run --with duckdb==1.4.4 python -m mewcode.evaluation.verified.prepare $data --long
docker pull python@sha256:a02e9c5406c416c504d6c9a1a306ff4080c3173f1008d192f953bd20382a2d5c
docker pull python@sha256:5be5aaecb962a41567bc8041f1e9e3432cb085b037fe057f9a562630b2e4b370
$img39 = python -m mewcode.evaluation.verified.environment $packages --python 3.9 --fetch --build
if ($LASTEXITCODE) { throw "构建 3.9 失败" }
$img310 = python -m mewcode.evaluation.verified.environment $packages --python 3.10 --fetch --build
if ($LASTEXITCODE) { throw "构建 3.10 失败" }
```

Docker Hub 连不上时，基础镜像源可将两条拉取命令的 `python@` 改为 `docker.m.daocloud.io/library/python@`，构建命令另加 `--registry daocloud`。Conda 源可加 `--mirror ustc`。已有本地材料时去掉 `--fetch` 即可离线校验和构建。每轮试验应复用同一组实际镜像 ID。独立重建的镜像可能有不同 ID，比较器会拒绝直接混算。

```powershell
$old = @("--case", "sphinx-doc__sphinx-7590", "--case", "sympy__sympy-13878", "--image", $img39)
$array = @("--case", "pydata__xarray-6992", "--image", $img310)
mewcode-verified calibrate --data $data @old --output "$run/cal-39"
if ($LASTEXITCODE) { throw "3.9 校准失败" }
mewcode-verified calibrate --data $data @array --output "$run/cal-310"
if ($LASTEXITCODE) { throw "3.10 校准失败" }

$shared = @("--data", $data, "--config", $cfg, "--task-calls", "36", "--max-tokens", "2304",
            "--timeout", "3000", "--worker-rounds", "2", "--context-window", "24576")
mewcode-verified run @shared @old --max-calls 72 --output "$run/long-39"
if ($LASTEXITCODE -gt 1) { throw "3.9 执行环境异常" }
mewcode-verified run @shared @array --max-calls 36 --output "$run/long-310"
if ($LASTEXITCODE -gt 1) { throw "3.10 执行环境异常" }
mewcode-verified-replay "$run/long-39" --data $data
mewcode-verified-replay "$run/long-310" --data $data
```

需要用指定 HTTPS 网关时，仅在 `run` 命令中显式加入 `--allow-remote`，并把 `--config` 指向相应配置。发往上游的内容包括公开问题、原仓库中模型读取的源码或测试、它自己生成的补丁内容和公开检查反馈。评测目录由校验过的发布归档临时生成。不会加载用户工作区、个人技能、私有系统提示或参考补丁。评分仍由本机容器完成，模型请求可能计费。

`--connect-retries 2` 允许对未建连的请求最多重试两次，默认不重试。每次都占用预算。响应中断、HTTP 错误和评分失败不会自动重新提交模型请求。远程和本机、不同重试设置或不同评测协议的结果必须分开比较。复判不会再次请求模型。

若要在本地集成测试中复查相同的校准及补丁还原，设置 `MEW_TEST_LONG_DATA`、`MEW_TEST_LONG_IMAGE_39` 和 `MEW_TEST_LONG_IMAGE_310`，运行 `python -m pytest -q tests/test_verified_long.py`。每组重新建容器，耗时受 CPU、依赖和缓存影响。将 `--compare` 指向同套测试条件下的另一份模型归档可做离线对照。得到的是选定版本和任务的配对记录，不能外推到 500 题、其他模型或官方榜单。


## 题面示例的独立复现

三题的主指标始终是数据集指定的目标修复、旧行为保留和任务是否按时解决。首轮正式成绩出来后，增加了[题面示例复现](../src/mewcode/evaluation/horizon/issue_examples.py)。它只解释模型补丁做到了哪一步，不能用于调度、模型提示或改写主指标。两套检查恰好都是 14 项，题目间的分布不同。

| 题目 | 正式目标数 | 事后示例数 | 示例要求 |
| --- | ---: | ---: | --- |
| Sphinx | 1 | 1 | 用原仓库的严格解析函数解析问题中报错的声明，序列化后完整保留原表达式 |
| SymPy | 1 | 12 | 对每个输入检查专用累积分布函数、无未求值积分及与独立数值的绝对差小于 `1e-11`。Erlang 整数输入还需不含浮点常量 |
| xarray | 12 | 1 | 执行问题里的索引设置和删除，检查数据变量长度、坐标集合与变量名的一致性和对象显示 |

针对每个任务单独新建容器输入，在原测试模块末尾追加示例，仅读取新增测试的执行记录。输入检查使用原仓库、参考实现和每个归档中的 `model.patch`。测试补丁不参与本项。原测试代码、正式提交和主指标均不改写。缺失、超时、跳过、意外退出等会标记为不完整，命令退出码为 2。命令退出码 0 表示所有诊断可判读，需看具体通过数。

SymPy 数值采用 Python 3.10 镜像内的 SciPy 1.11.4 独立计算。分布参数按原仓库密度函数换算。Dagum 对应 [Burr III](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.burr.html)，Fréchet 对应[逆 Weibull 分布](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.invweibull.html)。[均匀分布之和](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.irwinhall.html)在给定点用容斥公式，Kumaraswamy 在给定点用密度函数的直接积分。下列计算用于核对常量，复判无需额外安装 SciPy。

```python
from scipy import stats

expected = [
    stats.arcsine.cdf(1, scale=3),
    stats.burr.cdf(3, 1 / 5, 1 / 3, scale=2),
    stats.erlang.cdf(1, 1),
    stats.invweibull.cdf(3, 4 / 3, loc=2),
    stats.gamma.cdf(3, 0.1, scale=2),
    stats.invgamma.cdf(3, 5 / 7, scale=2),
    1 - (1 - (1 / 3) ** (1 / 123)) ** 5,
    stats.laplace.cdf(5, loc=2, scale=3),
    stats.logistic.cdf(2, loc=1, scale=0.1),
    stats.nakagami.cdf(2, 7 / 3),
    stats.t.cdf(2, 10),
    (2**5 - 5) / 120,
]
```

解压归档后，在有原镜像的机器上执行以下命令。`$data` 为上文已核验的公开仓库目录。

```powershell
$batches = Get-ChildItem -Directory .\results\api-swe-*-* | Select-Object -ExpandProperty FullName
python -m mewcode.evaluation.horizon.issue_examples --data $data --output .\example-replay.json @batches
```

也可以将 `{"kind":"examples","label":"公开输入复现","archive":"public-issue-examples.json","batches":["批次目录名"]}` 放入 `study.json` 的 `trials` 列表，复判时会核对诊断记录、镜像与补丁摘要。该条目的批次集合须与原诊断文件一致。
