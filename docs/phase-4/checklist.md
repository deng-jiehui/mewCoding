# MewCode · Phase 4 验收清单（Checklist）

> `pytest` = 自动化；`手动` = 真实终端 + 真实 API。全部勾选 = Phase 4 完成。

## A. 结构化系统提示

- [x] **C-1** `build_system()` 输出七个固定模块按优先级有序、env 块在其后、可选模块最后；模块间空行分隔 〔pytest〕
- [x] **C-2** 固定七模块 `cache=True`；env/可选模块 `cache=False` 〔pytest〕
- [x] **C-3** `config.system_prompt` 作为"自定义指令"追加而非整体替换（breaking change 生效）〔pytest〕
- [x] **C-4** 可选模块插槽接口存在（skill/memory 占位可注入 extra_modules）〔pytest〕

## B. 缓存通道

- [x] **C-5** anthropic payload：断点只在最后一个 cache=True 系统块与最后一个 tool spec；`cache_prompt=false` 时无任何 cache_control 〔pytest〕
- [x] **C-6** openai payload：system 拍平为单条消息含全部文本；无 cache_control 字段 〔pytest〕
- [x] **C-7** str system 旧调用兼容不炸 〔pytest〕
- [x] **C-8** 真实 API usage 显示 `cache_read`（openai 端 `cached_tokens` 归一化生效，命中为偶发属预期——服务端自动缓存不可控）〔手动〕
- [x] **C-9** `cache_prompt` 开关行为符合预期（anthropic 断点可控；openai 无显式缓存概念）〔手动〕

## C. system-reminder 注入

- [x] **C-10** 末条 user 消息尾部出现 `<system-reminder>`；conv 原件不被污染（长度/内容不变）〔pytest〕
- [x] **C-11** 系统约束模块声明了 reminder 语义（不当作用户输入回复）〔自查〕
- [x] **C-12** PlanModeReminder 节奏：第 1 轮完整、2–4 轮精简、第 5 轮完整 〔pytest〕
- [x] **C-13** `/plan` 后第 2 轮请求带 reminder；`/do` 后不再带 〔pytest + 手动〕
- [x] **C-14** plan 模式下多轮后模型仍记得只读约束（重发有效）〔手动〕

## D. 双重强化

- [x] **C-15** 六个工具 description 各含对应规则句 〔pytest〕
- [x] **C-16** "把某文件里 xxx 改掉"类任务：模型先 read_file 再 edit_file 〔手动〕
- [x] **C-17** 找文件/搜代码时优先 find_files/search_code 而非 run_command 〔手动〕

## E. 用量可见性

- [x] **C-18** 每轮 dim 用量行格式正确；无缓存字段时省略该段 〔pytest + 手动〕

## F. 回归与质量

- [x] **C-19** Phase 1–3 全部测试继续通过（共 109 项） 〔命令〕
- [x] **C-20** sysprompt/ 零 TUI/IO 依赖；中文注释；PEP8 〔自查〕
- [x] **C-21** `git status` 干净；无真实 key 入库 〔手动〕
