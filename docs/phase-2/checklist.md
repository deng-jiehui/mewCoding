# MewCode · Phase 2 验收清单（Checklist）

> `pytest` = 自动化验证；`手动` = 真实终端 + 真实 API。全部勾选 = Phase 2 完成。

## A. 工具注册与 Schema

- [x] **C-1** 六个工具（read_file / write_file / edit_file / run_command / find_files / search_code）注册到 registry，`specs()` 齐全 〔pytest〕
- [x] **C-2** 请求体断言：anthropic `tools[].input_schema`；openai `tools[].function.parameters`；均为合法 JSON Schema object 〔pytest〕

## B. 流式工具调用解析

- [x] **C-3** anthropic `input_json_delta` 碎片（跨多 delta）拼成完整 `ToolCallDone`；参数 JSON 正确还原 〔pytest〕
- [x] **C-4** openai `tool_calls[].function.arguments` 碎片按 index 累积；一个响应多个 call 全部产出且顺序正确 〔pytest〕

## C. 闭环与回灌

- [x] **C-5** 真实问答："读一下 config.example.yaml" → 模型调用 read_file → 结果回灌 → 模型用人话复述文件内容 〔手动，两后端各一〕
- [x] **C-6** `edit_file`：让模型改文件 —— old_string 唯一匹配成功；故意让它改不存在的内容 → "未找到原文" 错误回灌，模型换策略重试 〔手动 + pytest〕
- [x] **C-9** 工具失败（读不存在文件、写只读路径等）→ `is_error` 回灌，模型解释失败原因，REPL 不崩 〔手动 + pytest〕

## D. run_command

- [x] **C-7** 模型请求执行命令 → 终端弹 `执行 "..."? [y/N]`；输 y 真正执行并把 stdout/exit code 回灌 〔手动〕
- [x] **C-8** 输 n/回车 → "用户拒绝执行"回灌；超长命令（如 sleep 300）超时 → is_error 回灌 〔手动 + pytest〕

## E. 输出截断

- [x] **C-10** 让模型读 >2000 行文件 / 跑输出巨大的命令 → 结果截断且带"已截断"标注，模型知晓没看全 〔pytest + 手动〕

## F. 边界行为

- [x] **C-11** 构造场景让模型拿到结果后再次请求工具 → 不执行，TUI 提示 Phase 3；用户可继续对话 〔手动〕
- [x] **C-12** TUI 状态行：`▸ read_file(path="...")` → `✓ 返回 N 行` / `✗ ...` 格式正确 〔手动〕
- [x] **C-13** 流式期间 Esc/Ctrl+C 中断（含工具执行中）→ 取消，REPL 存活，半截消息不入历史 〔手动〕
- [x] **C-14** 含 tool_use/tool_result 的历史继续对话（追问刚读的文件细节）正常 〔手动〕

## G. 代码质量

- [x] **C-15** `pytest` 全部通过（Phase 1 + Phase 2） 〔命令〕
- [x] **C-16** 新增公共接口类型标注完整；注释中文；PEP8 〔自查〕
- [x] **C-17** `git status` 干净；无真实 key 入库 〔手动〕
