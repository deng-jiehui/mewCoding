# MewCode

MewCode 是一个运行在终端里的 AI 编程助手。它通过对话理解开发任务，调用本地工具读取、搜索和修改代码，并在执行工具前经过权限检查。项目目前支持 Anthropic 和 OpenAI 协议的模型接口。

## 主要功能

- **交互式编程**：流式展示模型回复、工具调用和用量；支持中断当前任务。
- **内置工具**：读取、写入和编辑文件，查找文件、搜索代码，以及运行命令。
- **权限控制**：提供 `strict`、`default`、`permissive` 三种模式；支持命令黑名单、路径沙箱、规则文件和交互确认。
- **计划模式**：通过 `/plan` 限制为只读工具，先制定方案，再用 `/do` 返回执行模式。
- **MCP 扩展**：可连接 stdio 或 Streamable HTTP 类型的 MCP Server，使用其提供的工具。
- **上下文管理**：长对话中可将较大的工具结果存盘并生成预览，在接近上下文窗口限制时尝试摘要；支持 `/compact` 手动触发。

## 快速开始

要求 Python 3.10 或更高版本。建议在虚拟环境中安装：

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
mewcode
```

macOS / Linux 示例：

```bash
cp config.example.yaml mewcode.yaml
export ANTHROPIC_API_KEY="你的 API Key"
mewcode
```

`mewcode.yaml` 已被 Git 忽略。也可以通过 `mewcode --config PATH` 指定配置文件；未指定时依次查找当前目录的 `mewcode.yaml` 和 `~/.mewcode/config.yaml`。`mewcode --version` 可查看版本。

使用 OpenAI 协议时，将 `protocol` 改为 `openai` 并配置对应的模型、密钥及服务地址；`base_url` 的具体格式见 [`config.example.yaml`](config.example.yaml)。

## 交互命令

| 命令 | 作用 |
| --- | --- |
| `/help` | 查看内置帮助 |
| `/plan` / `/do` | 进入只读计划模式 / 返回执行模式 |
| `/mode [strict\|default\|permissive]` | 查看或切换权限模式；输入时也可按 Shift+Tab 切换 |
| `/compact` | 手动尝试压缩上下文 |
| `/clear` | 清空当前对话历史 |
| `/exit` 或 `/quit` | 退出程序 |

流式输出期间可按 Esc 或 Ctrl+C 中断当前任务；Ctrl+D 可退出输入界面。对话历史仅保存在当前进程内，重启后不会恢复；输入历史另存于 `~/.mewcode/history`。

## 配置与安全

更多可选项（如 `max_tokens`、`context_window`、`permission_mode`、`mcp_servers`）见 [`config.example.yaml`](config.example.yaml)。默认权限模式会在需要时提示用户确认工具调用；`permissive` 会放行未被前置限制拦截的调用，使用前请确认工作目录和权限配置。

MCP Server 可在用户级 `~/.mewcode/config.yaml` 或项目级 `mewcode.yaml` 的 `mcp_servers` 中配置，同名条目以项目级为准。权限规则文件可分别放在 `~/.mewcode/rules.yaml`、项目的 `.mewcode/rules.yaml` 和 `.mewcode/rules.local.yaml`。

## 评测反馈与经验提炼

可以导入已有评测归档，复核结果、管理学习队列并提炼待验证经验。见[使用说明](docs/evaluation.md)。

## 开发与测试

项目采用 `src/` 布局：`agent/` 实现任务循环，`providers/` 对接模型接口，`tools/` 管理内置工具，`permission/` 负责权限判定，`mcp/` 负责扩展工具连接，`compaction/` 管理上下文，`tui/` 实现终端交互。分阶段设计资料位于 `docs/`。

安装开发依赖并运行测试：

```bash
python -m pip install -e ".[dev]"
python -m pytest
```
