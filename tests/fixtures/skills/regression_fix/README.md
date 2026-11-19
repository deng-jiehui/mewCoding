# 修改前后重放开发样例

本例演示如何使用现有命令工具，核对旧参数修复与保留行为。只依赖 Python 标准库，不调用模型。
这是公开的开发样例，不能作为未见评测题，也不代表真实模型的修复成功率。

## 问题与固定检查

`request_options.py` 遗漏了旧参数 `timeout` 到 `request_timeout` 的映射。
约定旧参数应与新参数等效，零值必须保留；新旧参数同时出现时应抛出 TypeError。
`check_request_options.py` 固定六项检查，修改候选代码时保持它不变。

| 检查 | 类型 | 预期 |
| --- | --- | --- |
| test_old_alias | 目标 | timeout=10 得到 request_timeout=10 |
| test_zero_alias | 目标 | timeout=0 得到 request_timeout=0 |
| test_new_parameter | 保留行为 | request_timeout=15 仍得到 15 |
| test_default | 保留行为 | 不传参数仍得到 30 |
| test_unknown_parameter | 保留行为 | timout 等未知参数仍抛出 TypeError |
| test_conflicting_parameters | 保留行为 | 同时传入新旧参数仍抛出 TypeError |

## 在临时副本中运行

在项目根目录使用 PowerShell。下面使用本项目已有的虚拟环境解释器执行开发样例；
真实任务的解释器和测试命令需根据目标项目确认。

```powershell
$replayPython = (Resolve-Path .venv/Scripts/python.exe).Path
$replaySource = (Resolve-Path tests/fixtures/skills/regression_fix).Path
$replayDir = Join-Path ([IO.Path]::GetTempPath()) ("mewcode-replay-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $replayDir | Out-Null
Copy-Item -LiteralPath (Join-Path $replaySource request_options.py) -Destination $replayDir
Copy-Item -LiteralPath (Join-Path $replaySource check_request_options.py) -Destination $replayDir
Push-Location -LiteralPath $replayDir
& $replayPython -B -X utf8 -m unittest discover -s . -p check_request_options.py -v
```

修改前应运行六项检查：两项旧参数检查在目标函数中抛出 TypeError，四项保留行为通过。
命令退出码为 1，汇总为 `FAILED (errors=2)`。这是目标调用的行为错误，
与检查模块无法导入、导致目标根本没有执行的情况不同。`-B` 避免快速修改时复用旧字节码。

在临时副本的 `request_options.py` 中，将函数修改为下面的实现，保留检查文件：

```python
def build_request(**options):
    """映射旧别名，保留新参数、默认值和错误输入约定。"""
    if "timeout" in options:
        if "request_timeout" in options:
            raise TypeError("不能同时传入 timeout 和 request_timeout")
        options["request_timeout"] = options.pop("timeout")
    request_timeout = options.pop("request_timeout", 30)
    if options:
        raise TypeError("不支持的参数: " + ", ".join(sorted(options)))
    return {"request_timeout": request_timeout}
```

重跑同一条命令，再返回原目录：

```powershell
& $replayPython -B -X utf8 -m unittest discover -s . -p check_request_options.py -v
Pop-Location
```

此时应为六项通过、退出码 0。临时目录保留供查看；不要修改仓库内的缺陷原件，
不要通过 reset 或更换检查预期制造前后结果。

## 如何整理结论

由 Agent 根据原命令结果整理即可，无需生成 before.json、after.json 或调用比较脚本。
真实 Agent 运行时使用已有 run_command，记录执行目录、命令、版本或改动状态，
并引用已有工具结果或证据 ID；本地手工运行没有 evidence_id 时明确说明。

| 检查 | 修改前 | 修改后 | 结论 |
| --- | --- | --- | --- |
| 旧参数与零值 | 两项调用报错 | 两项通过 | 目标行为已修复 |
| 新参数、默认值、未知参数及冲突 | 四项通过 | 四项通过 | 本次覆盖的保留行为通过 |

也可以在临时候选中删除拒绝未知参数的 `if options` 分支，再重跑同一命令。
此时旧参数检查仍通过，但 test_unknown_parameter 失败，说明修复引入回归，不能交付为全部修复。
若根本未修改缺陷代码，旧参数错误应继续存在；若漏跑一侧或更换断言，结论只能是未验证或不可直接比较。

## 自动复核

在项目根目录运行：

```powershell
.venv/Scripts/python.exe -m pytest tests/test_skill_regression_replay.py -q
```

检查使用临时副本，通过真实 ToolRegistry 和 RunCommandTool 执行，覆盖原始失败、
候选修复、保留行为回归及检查模块缺失。它验证样例与现有命令链路，不证明模型会自主正确修复。

## 完整 Skill 接线案例（T1.5）

在项目根目录运行下面的命令，不需要 API Key 或远程模型：

```powershell
.venv/Scripts/python.exe -m pytest tests/test_skill_regression_fix.py -q -s
```

每项检查会建立独立的临时 Git 仓库，并将当前内置 regression-fix 资源复制到任务目录外，
通过真实 AgentLoop、SkillTool、SkillReminder、PermissionEngine、文件工具和 run_command 走通。
本例使用 permissive 模式，仍执行路径沙箱与命令黑名单；激活后只为 read_file 补充该 Skill 的 references 范围，不放开外部写入。显式拒绝、默认模式确认、Hook、白名单及真实 Skill fork 的隔离另由 `tests/test_skill_reference_permissions.py` 验证。

```text
激活 Skill → 执行准备 → 从实际资源目录读取索引与兼容参考
→ 读取源码和固定检查 → 复现两项目标错误 → 编辑临时候选
→ 同一命令重跑六项检查 → 回传引用实际证据的报告
```

LocalRepairProvider 是测试代码，预先规定工具调用顺序和候选补丁；
路径从激活结果与索引读取，检查结论从真实工具输出核对，证据 ID 从实际回灌获取。
因此它能发现断开的接线、错误路径、丢失的结果或证据，不能衡量模型自主规划、参考选择和修复能力。

| 场景 | 本地验证行为 |
| --- | --- |
| success | 准备成功，目标由两项报错变通过，四项保留行为始终通过 |
| prepare_missing | 缺少准备脚本时仍有正文与参考，继续检查并在报告中说明准备不可用 |
| reference_missing | 缺少兼容参考时错误实际回灌，报告尚未验证，未执行编辑 |
| command_denied | 原 Hook 拒绝复现命令，报告尚未验证，未执行编辑或绕过权限 |

异常分支验证可控 Provider 对原工具结果的接收；其中停止修改是这个案例预设的选择，
不将“参考缺失就必须停止”或固定工具顺序写入产品运行逻辑。真实 Agent 仍自主判断替代路径。
准备仅在一次激活时执行，后续请求复用同一 Reminder 内容；参考正文通过 read_file 按需进入工具结果。
每条外层工具结果均绑定既有 EvidenceStore，命令证据保留真实退出码、输入和版本快照，
SessionStore 将对应 evidence_id 写入同一会话 JSONL；无需新建结果或证据体系。

命令的 `-s` 会显示各场景的临时目录和报告，可按下面的位置查看产物：

| 相对于输出的临时目录 | 产物 |
| --- | --- |
| `缺陷项目/request_options.py` | 候选代码；失败分支保持原件 |
| `缺陷项目/check_request_options.py` | 前后保持不变的六项检查 |
| `installed-skills/regression-fix/` | 本次案例使用的 Skill 副本 |
| `缺陷项目/.mewcode/sessions/regression-fix-local.jsonl` | 用户消息、实际工具调用、结果、证据 ID 和最终回复 |
| `缺陷项目/.mewcode/context/<身份散列>/evidence/` | 实际工具结果与命令前后版本快照 |
| `artifacts/report.md` | 本地 Provider 交付报告，含实际证据引用及限制 |

产物位于 pytest 临时目录，可能被后续 pytest 清理；需要留存时自行复制相关产物。
测试只修改自己的临时副本，并在临时仓库创建初始提交以核对版本；不创建远程 Provider，
不提交或推送当前开发项目，不切换当前工作区版本。
T3.2 的版本与使用记录已接入原 JSONL；T3.4 已通过多形态生命周期和旧 Skill 的本地综合验收。
本案例与综合检查均不作为 T4 的真实模型效果数据。
