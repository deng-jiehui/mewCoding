# MewCode · Phase 1 需求规格（Spec）

> 状态：已与需求方确认 | 日期：2026-10-08

## 1. 背景与目标

从零构建命令行 AI 助手 **MewCode**（类 Claude Code 的 Coding Agent），Python 实现。

Phase 1 目标：用户在终端启动 MewCode 后进入交互式 TUI，输入问题 → 调用大模型 API → 回复**流式逐字打印**；支持多轮对话（AI 记住上下文）；通过 YAML 配置在 Anthropic / OpenAI 两种协议间切换。

本阶段是后续 Agent 能力（tool use、文件操作、代码编辑）的地基：Provider 抽象层、配置体系、异步流式管线必须为扩展留好接口。

## 2. 范围

### 本阶段做

- 交互式 TUI：持续输入循环、输入历史、流式逐字输出、中断生成、斜杠命令
- 多轮对话：完整消息历史随每次请求发送
- Anthropic Messages API 后端（SSE 流式，含 extended thinking 展示）
- OpenAI Chat Completions API 后端（SSE 流式，兼容 `reasoning_content` 推理字段）
- YAML 配置文件（四核心字段 + 少量可选项）
- Provider 抽象层：统一流式事件接口，新增后端 = 一个子类 + 一行注册
- 单元测试：SSE 解析、配置加载、两个 Provider（mock HTTP）、会话历史

### 本阶段不做（明确排除）

- tool use / function calling
- 文件读写、代码编辑、命令执行等一切 agent 能力
- 会话持久化到磁盘（历史仅存活于内存，退出即丢失）
- Markdown 排版渲染 / 代码高亮（流式输出为纯文本，thinking 用暗色样式区分）
- token 用量 / 费用展示（usage 解析并存入内部事件，不做 UI）
- 多配置 profile 切换、运行时换模型

## 3. 功能需求

| 编号 | 需求 | 验收要点 |
|------|------|----------|
| FR-1 | 启动：安装后可用 `mewcode` 命令（或 `python -m mewcode`）启动，显示欢迎横幅（当前 protocol + model） | checklist C-1 |
| FR-2 | 配置加载：按 `--config PATH` > `./mewcode.yaml` > `~/.mewcode/config.yaml` 顺序查找；缺失/非法给出明确报错并退出 | C-2 |
| FR-3 | `api_key` 支持 `${ENV_VAR}` 环境变量展开，避免明文落盘 | C-3 |
| FR-4 | 输入问题 → SSE 流式逐字打印回复（不等全文生成完） | C-5 |
| FR-5 | 多轮记忆：历史消息完整回传，能引用前文内容 | C-7, C-8 |
| FR-6 | thinking 流：`thinking_budget > 0` 且后端支持时，思考过程实时打印（暗色斜体样式与正文区分） | C-9, C-12 |
| FR-7 | 中断：流式输出期间 Esc / Ctrl+C 立即取消当前生成，半截回复处理见 §6 决策 | C-16, C-17 |
| FR-8 | 斜杠命令：`/help` `/clear`（清空历史）`/exit` `/quit` | C-8, C-18 |
| FR-9 | 退出：Ctrl+D 或 `/exit`，优雅退出，退出码 0 | C-18 |
| FR-10 | 错误兜底：网络失败、非 2xx、SSE 异常 → 红字提示，**不退出** REPL，可继续对话 | C-21 ~ C-23 |
| FR-11 | 空输入、纯空白行不发送请求 | C-19 |

## 4. 非功能需求

- **NFR-1 可扩展性**：新增协议后端只需实现 `Provider.stream()` 并在 factory 注册，TUI / 会话层零改动
- **NFR-2 平台**：Windows 10+ / macOS / Linux 终端可用；Python ≥ 3.10
- **NFR-3 依赖最小化**：运行时依赖仅 httpx、pyyaml、prompt_toolkit、rich
- **NFR-4 安全**：api_key 不写进任何代码/测试/文档；支持环境变量间接引用
- **NFR-5 代码风格**：PEP8，注释用中文，类型标注全覆盖公共接口

## 5. 配置文件

文件名：`mewcode.yaml`（或 `--config` 指定任意路径）

```yaml
# 四个核心字段（必填）
protocol: anthropic              # anthropic | openai
model: claude-sonnet-4-5
base_url: https://api.anthropic.com
api_key: ${ANTHROPIC_API_KEY}    # 支持 ${ENV} 展开，也接受明文

# 可选字段
thinking_budget: 4096            # >0 开启 extended thinking（仅 anthropic；默认 0 关闭）
max_tokens: 8192                 # 默认 8192；开启 thinking 时必须 > thinking_budget
system_prompt: "你是一个编程助手"  # 可选系统提示词
request_timeout: 120             # 秒，默认 120
```

**base_url 约定**（遵循各生态惯例，减少 surprises）：

| protocol | endpoint 拼接规则 | 推荐 base_url 值 |
|----------|-------------------|------------------|
| anthropic | `{base_url}/v1/messages` | `https://api.anthropic.com`（官方惯例不含 /v1） |
| openai | `{base_url}/chat/completions` | `https://api.openai.com/v1`（OpenAI 生态惯例含 /v1） |

## 6. 关键行为决策

- **中断后的历史**：流式被中断时，已输出的部分内容**不写入**对话历史（半成品回复会让后续上下文混乱）。终端里已打印的内容不清除。
- **thinking 与历史**：历史只回传正文 text；thinking 内容不回传（Anthropic 对纯对话的多轮 thinking 不作要求，省去 signature 管理）。
- **system 消息**：Anthropic 走顶层 `system` 字段；OpenAI 走 `messages[0]` role=system。
- **OpenAI 推理流**：`delta.reasoning_content`（deepseek-r1 等）映射为 thinking 事件展示。

## 7. 技术选型（已确认）

| 层面 | 选型 |
|------|------|
| HTTP | httpx（`client.stream` + 手写 SSE 行解析） |
| TUI | prompt_toolkit（异步输入循环）+ rich（样式输出） |
| 并发 | asyncio 全链路 |
| 配置 | PyYAML |
| 测试 | pytest + pytest-asyncio + httpx.MockTransport |
| 打包 | pyproject.toml + hatchling，`mewcode` console script |

## 8. 成功标准

见 [checklist.md](checklist.md) —— 全部勾选即 Phase 1 完成。
