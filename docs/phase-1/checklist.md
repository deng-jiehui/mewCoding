# MewCode · Phase 1 验收清单（Checklist）

> 验收方式：每项标注了验证手段。**全部勾选 = Phase 1 完成。**
> `pytest` 列：跑对应测试；`手动` 列：真实终端操作验证。

## A. 启动与配置

- [x] **C-1** 安装后 `mewcode` 与 `python -m mewcode` 均可启动，显示欢迎横幅（含 protocol + model） 〔手动〕
- [x] **C-2** 无配置文件 → 明确报错退出；`--config` 指定路径优先于 `./mewcode.yaml` 〔pytest + 手动〕
- [x] **C-3** `api_key: ${VAR}` 正确展开；变量未定义 → ConfigError 指明变量名 〔pytest〕
- [x] **C-4** 缺 `protocol`/`model`/`base_url`/`api_key` 任一 → ConfigError 指明字段名；`protocol: xxx` 非法值同样报错 〔pytest〕

## B. 流式输出

- [x] **C-5** 提问后回复**逐字**出现（肉眼可见递增，非一次性刷出） 〔手动〕
- [x] **C-6** SSE 解析：多行 data、命名 event、注释行、CRLF、流尾无空行 flush 〔pytest〕

## C. 多轮对话

- [x] **C-7** 第一轮告诉 AI 一个事实（如"记住数字 42"），第二轮能正确引用 〔手动，两个后端各一次〕
- [x] **C-8** `/clear` 后再问同一问题，AI 不再记得前文 〔手动〕

## D. Thinking

- [x] **C-9** anthropic + `thinking_budget > 0`：思考过程实时打印，样式（暗色）与正文明显区分，正文前有分隔收尾 〔手动〕
- [x] **C-10** `thinking_budget` 缺省/0 → 请求体不含 `thinking` 字段 〔pytest〕
- [x] **C-11** thinking 开启时请求体不含 `temperature`；`thinking_budget < max_tokens` 校验生效 〔pytest〕
- [x] **C-12** openai 后端遇到 `reasoning_content` 字段 → 以 thinking 样式打印 〔pytest + 手动（如模型支持）〕

## E. 双后端

- [x] **C-13** anthropic 配置真实走通完整问答 〔手动〕
- [x] **C-14** openai 配置真实走通完整问答 〔手动〕
- [x] **C-15** 请求断言：anthropic → `{base}/v1/messages` + `x-api-key` 头；openai → `{base}/chat/completions` + `Authorization: Bearer` 头 〔pytest〕

## F. 交互控制

- [x] **C-16** 流式输出中 Esc / Ctrl+C 立即中断，提示已取消，REPL 不退出，可继续提问 〔手动〕
- [x] **C-17** 中断的半截回复不写入历史（继续对话不混乱） 〔手动〕
- [x] **C-18** `/help` 列出命令；`/exit` `/quit` Ctrl+D 均优雅退出，退出码 0 〔手动〕
- [x] **C-19** 空行 / 纯空格输入不触发 API 请求 〔手动〕
- [x] **C-20** 输入历史：↑ 键召回上一条输入 〔手动〕

## G. 错误兜底

- [x] **C-21** 错误 api_key → 红字 HTTP 401 提示，REPL 不退出 〔手动 + pytest 非 200 用例〕
- [x] **C-22** 不可达 base_url → 网络错误提示，REPL 不退出 〔手动〕
- [x] **C-23** 流中途断网 → ProviderError 提示，已输出内容保留显示但不入历史 〔手动〕

## H. 代码质量

- [x] **C-24** `pytest` 全部通过 〔命令〕
- [x] **C-25** 公共接口类型标注完整；注释为中文；PEP8 〔自查〕
- [x] **C-26** 仓库中无任何真实 api_key；`mewcode.yaml` 在 .gitignore 中 〔手动：`git status` + 全文搜 `sk-`〕
