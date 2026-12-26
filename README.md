# MewCode

MewCode 在终端和桌面端提供编程助手，支持 Anthropic 和 OpenAI 协议。独立的网页后端面向通用问答、看图和联网研究。

| 使用场景 | 入口 | 说明 |
| --- | --- | --- |
| 自动分工、代码修改和验证 | `mewcode` 或桌面版 | [任务调度、成本和权限](docs/adaptive-coding.md) |
| 记忆用户偏好、查看和回退技能经验 | `/learn show` 或 `mewcode-learn show` | [学习与撤销](docs/adaptive-coding.md#技能如何迭代) |
| 多租户对话、图片、流式输出和多源检索 | `mewcode-web` | [启动服务和接入网页](docs/web-assistant.md) |
| 长任务对照、离线复判与真实仓库测试 | `mewcode-horizon`、`mewcode-verified` | [题库与复测命令](docs/long-horizon-evaluation.md) · [模型实测](docs/long-horizon-results.md) |

[跨平台验收记录与复测方法](docs/assistant-validation.md)

## 主要功能

- **交互式编程**：流式展示模型回复、工具调用和用量；支持中断当前任务。
- **内置工具**：读取、写入和编辑文件，查找文件、搜索代码，以及运行命令。
- **权限控制**：提供 `strict`、`default`、`permissive` 三种模式；支持命令黑名单、路径沙箱、规则文件和交互确认。
- **计划模式**：通过 `/plan` 限制为只读工具，先制定方案，再用 `/do` 返回执行模式。
- **MCP 扩展**：可连接 stdio 或 Streamable HTTP 类型的 MCP Server，使用其提供的工具。
- **上下文管理**：长对话中可将较大的工具结果存盘并生成预览，在接近上下文窗口限制时尝试摘要；支持 `/compact` 手动触发。

## 快速开始

### 桌面版

打开 macOS 的 `.dmg` 或 Windows 的 `.exe` 安装包安装 MewCode。桌面版内置 Python 和 MewCode 引擎。打开应用后选择项目目录，在「模型设置」中填写协议、API 地址、模型名称和密钥，即可通过底部输入框发消息。取消勾选「记住 API 密钥」可以让密钥只在本次应用运行期间有效。

发行包构建和下载说明见 [桌面版打包](desktop/README.md)。

### 命令行版

要求 Python 3.11 或更高版本。建议在虚拟环境中安装：

```bash
python -m venv .venv
python -m pip install -e .
```

> 使用虚拟环境时，先按当前操作系统的方式激活 `.venv`，再运行安装和后续命令。

将根目录的 `config.example.yaml` 复制为 `mewcode.yaml`，按所使用的服务修改 `protocol`、`model`、`base_url` 和 `api_key`。例如使用 Anthropic 协议时，可保留样例中的 `${ANTHROPIC_API_KEY}`，并在终端设置相应环境变量；不要把真实密钥提交到版本库。

Windows PowerShell 示例：

```powershell
Copy-Item config.example.yaml mewcode.yaml
$env:ANTHROPIC_API_KEY = "你的 API Key"
mewcode --config mewcode.yaml
```

macOS / Linux 示例：

```bash
cp config.example.yaml mewcode.yaml
export ANTHROPIC_API_KEY="你的 API Key"
mewcode --config mewcode.yaml
```

`mewcode.yaml` 已被 Git 忽略。用 `mewcode --config PATH` 指定配置文件。工作区授信后也可直接运行 `mewcode`，优先读取项目的 `mewcode.yaml`，其后使用 `~/.mewcode/config.yaml`。`mewcode --version` 可查看版本。

使用 OpenAI 协议时，将 `protocol` 改为 `openai` 并配置对应的模型、密钥及服务地址；`base_url` 的具体格式见 [`config.example.yaml`](config.example.yaml)。

## 网页搜索

本节配置本地编程助手。通用网页后端使用单独的服务端配置，见[网页后端的检索设置](docs/web-assistant.md#搜索与证据)。

在当前使用的 YAML 配置中添加 `web_search`，重启后就可以让 Agent 搜索公开网页，例如「查 Python 官方文档，给出 asyncio.TaskGroup 的用法和来源」。命令行版使用正常的配置文件查找顺序。桌面版读取 `~/.mewcode/config.yaml` 和工作目录下的 `mewcode.yaml`，项目配置优先。

```yaml
web_search:
  provider: deepseek
  api_key: ${DEEPSEEK_API_KEY}
```

切换到 Tavily 时，把 `provider` 改为 `tavily`，并使用 `${TAVILY_API_KEY}`。省略 `api_key` 时会读取对应名称的环境变量。桌面版使用环境变量时，启动应用的环境需要提供该变量。未配置时工具默认关闭，也可显式设置 `web_search: false`。

也可以用 `web_search: {provider: mewcode}` 连接[本项目的在线搜索后端](docs/web-assistant.md#连接通用网页索引)。在进程环境设置 `MEW_WEB_BASE_URL` 和 `MEW_WEB_USER_TOKEN`，由后端调用真实搜索服务，返回访问时间、来源与覆盖缺口。通用网页索引可以使用[随附的 SearXNG 配置](compose.search.yaml)。

`web_search` 可在计划模式中使用，并沿用现有的权限规则与交互确认。查询发送给选定的服务，每次默认返回最多 5 条结果，最多可请求 10 条。结果包含标题、链接、摘要和可用的日期。

| 方案 | 适用场景 |
| --- | --- |
| DeepSeek Search | 官方独立搜索 API，使用 DeepSeek API Key，支持域名、日期等查询语法。已接入。[官方文档](https://api-docs.deepseek.com/guides/search/) |
| Tavily Search | 面向 Agent 的搜索服务，直接返回相关网页片段。已接入。[官方文档](https://docs.tavily.com/documentation/api-reference/endpoint/search) |
| Brave Search | 使用独立网页索引，提供通用搜索和面向模型的 LLM Context 接口。[官方文档](https://api-dashboard.search.brave.com/documentation/services/llm-context) |
| Exa | 适合用自然语言发现相关页面，搜索时可直接返回高亮片段。[官方文档](https://exa.ai/docs/reference/search) |
| SearXNG | 可自建的聚合搜索，需要自行维护实例和上游引擎，并开启 JSON 输出。[官方文档](https://docs.searxng.org/dev/search_api.html) |

## 交互命令

| 命令 | 作用 |
| --- | --- |
| `/help` | 查看内置帮助 |
| `/plan` / `/do` | 进入只读计划模式 / 返回执行模式 |
| `/mode [strict\|default\|permissive]` | 查看或切换权限模式；输入时也可按 Shift+Tab 切换 |
| `/learn show` | 查看当前偏好和技能经验，支持 `good`、`bad`、`rollback`、`forget` |
| `/compact` | 手动尝试压缩上下文 |
| `/clear` | 清空当前对话历史 |
| `/exit` 或 `/quit` | 退出程序 |

流式输出期间可按 Esc 或 Ctrl+C 中断当前任务；Ctrl+D 可退出输入界面。默认开启会话存档，可通过 `/resume` 恢复。输入历史另存于 `~/.mewcode/history`。

## 配置与安全

更多可选项（如 `max_tokens`、`context_window`、`permission_mode`、`mcp_servers`）见 [`config.example.yaml`](config.example.yaml)。默认权限模式会在需要时提示用户确认工具调用；`permissive` 会放行未被前置限制拦截的调用，使用前请确认工作目录和权限配置。

MCP Server 可在用户级 `~/.mewcode/config.yaml` 或项目级 `mewcode.yaml` 的 `mcp_servers` 中配置，同名条目以项目级为准。权限规则文件可分别放在 `~/.mewcode/rules.yaml`、项目的 `.mewcode/rules.yaml` 和 `.mewcode/rules.local.yaml`。

## 运行隔离与交付验证

命令默认使用本机隔离。macOS 使用 Seatbelt，Linux 依赖 bubblewrap，Windows 缺少本机隔离后端时会拒绝运行。用户可在外部已隔离的环境中用启动变量 `MEWCODE_COMMAND_SANDBOX=off` 显式选择直接执行。命令与子进程使用精简环境。

项目级可执行扩展需要用户授信。在用户目录的 `~/.mewcode/trusted-workspaces.yaml` 添加项目的绝对路径并重启 MewCode。

```yaml
workspaces:
  - /path/to/project
```

可信项目可以在 `mewcode.yaml` 中配置 `verification_commands`。执行文件工具或可能写入的命令后，Agent 正常结束时会用同一套权限与隔离策略执行检查，并报告通过、未通过或未运行。

CLI 支持 `mewcode --prompt "查找入口文件" --plan --allow-tool find_files`，逐行输出 JSON 事件。交互式 CLI 可用 `/changes [轮次]` 查看差异和验证结果，用 `/undo <轮次> confirm` 还原本轮记录的文件编辑。桌面版的「上下文与权限」提供相同操作。文件发生后续修改时会中止撤销。

## 评测反馈与经验提炼

可以导入已有评测归档，复核结果、管理学习队列并提炼待验证经验。见[使用说明](docs/evaluation.md)。

## 开发与测试

项目采用 `src/` 布局：`agent/` 实现任务循环，`providers/` 对接模型接口，`tools/` 管理内置工具，`permission/` 负责权限判定，`mcp/` 负责扩展工具连接，`compaction/` 管理上下文，`tui/` 实现终端交互。分阶段设计资料位于 `docs/`。

安装开发依赖并运行测试：

```bash
python -m pip install -e ".[dev,evaluation,web]"
python -m pytest
```
