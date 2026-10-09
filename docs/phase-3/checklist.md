# MewCode · Phase 3 验收清单（Checklist）

> `pytest` = 自动化；`手动` = 真实终端 + 真实 API。全部勾选 = Phase 3 完成。

## A. Agent Loop

- [x] **C-1** 给一个多步任务（如"看看 src/ 结构，说说这个项目是干什么的"）：模型自主连续调用工具，中间无需催促，最终给出答复 〔手动〕
- [x] **C-2** `max_iterations=3` 配一个会反复调工具的提示 → 第 3 轮后停止并警告提示；config 缺省为 30，`max_iterations: 0` 报 ConfigError 〔pytest + 手动〕
- [x] **C-3** 连续两轮全是未知工具调用 → `unknown_tool` 停止 + 提示 〔pytest〕
- [x] **C-4** 流式中和工具执行中各 Esc/Ctrl+C 一次 → `cancelled` 提示；`/help`/下一轮提问正常；含 tool_use 的历史不产生协议 400（中断补齐生效） 〔pytest + 手动〕
- [x] **C-5** 坏 key/断网触发流出错 → AgentError 红字 + 循环结束，REPL 存活 〔手动〕

## B. 事件流与展示

- [x] **C-6** 事件覆盖断言：一轮含 thinking+text+call 的剧本，产出 RoundStart/ThinkOut/TextOut/ToolCallStart/ToolCallEnd/UsageOut/AgentDone 〔pytest〕
- [x] **C-11** TUI：调用行 `▸ name(摘要)`、结果行 `✓ N 行`/`✗ ...`、max_iterations/unknown_tool/cancelled 各有人话提示 〔手动〕

## C. 分批执行

- [x] **C-7** 剧本 `[ro,ro,unsafe,ro]`（ro=read_only）：两段 ro 各自并发，unsafe 串行，ToolCallEnd 顺序与调用序一致 〔pytest〕

## D. Plan Mode

- [x] **C-9** `/plan` 后"给这个项目加个配置文件热重载的计划"→ 模型只用 read_only 工具出计划；若它试图写文件/跑命令 → 收到"计划模式不允许"错误回灌（先判未知工具后判权限） 〔手动 + pytest allow_read_only〕
- [x] **C-10** `/do` 恢复全量工具，toolbar `· PLAN` 角标消失 〔手动〕
- [x] **C-12** plan 模式下 run_command 不弹确认直接拒（被 allow_read_only 拦在 confirm 之前） 〔手动〕

## E. 历史一致性

- [x] **C-8** 多轮工具调用后追问细节 → 续聊正常（tool_use/tool_result 配对完整，两后端不 400） 〔手动〕

## F. 代码质量

- [x] **C-13** `pytest` 全部通过（Phase 1+2+3，共 90 项） 〔命令〕
- [x] **C-14** agent/ 层零 TUI/IO 依赖（import 检查）；类型标注完整；注释中文；PEP8 〔自查〕
- [x] **C-15** `git status` 干净；无真实 key 入库 〔手动〕
