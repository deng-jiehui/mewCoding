# MewCode 桌面版

桌面界面使用 TypeScript 和 Electron，通过本地管道向内置 Python 引擎发送结构化消息。聊天区展示流式回复、工具调用参数与结果、权限确认和模型用量。模型协议、地址、名称和密钥在应用内设置。

左侧按当前项目列出会话。选择已有记录即可查看和继续对话，搜索框匹配标题和消息正文。按 `⌘K` 或 Windows 上的 `Ctrl+K` 可聚焦搜索。会话选项支持重命名、归档、恢复和删除。记录保存在项目的 `.mewcode/sessions/`，兼容已有的 JSONL 存档。设置 `session_persist: false` 时仍可查看旧档。新版存档在整理模型上下文时保留原始对话记录。

「工作区工具」提供会话状态、上下文整理、代码审查、技能、记忆和项目指令、子 Agent 任务、Git 工作树、MCP 服务、Hooks 和工具清单。其他引擎设置沿用 `~/.mewcode/config.yaml` 和项目的 `mewcode.yaml`，项目配置优先。Hooks 可在集成页启用，执行与完全访问模式会运行启用的 Hooks。

工具模式默认为「执行」，遇到需要授权的工具会请求确认。「只读」仅允许只读工具。「严格规则」按已配置的规则授权。「完全访问（Full Access）」自动放行原本需要确认的调用，命令黑名单、路径沙箱和显式权限规则仍然生效。新建对话时恢复「执行」。

会话侧栏和搜索参考了 [ChatGPT macOS 桌面版发布说明](https://help.openai.com/en/articles/9703738-macos-app-release-notes) 和 [ChatGPT 归档帮助](https://help.openai.com/en/articles/8809935-how-to-delete-and-archive-chats-in-chatgpt)。

## 本机打包

在目标系统及架构上准备 Node.js 24、npm、uv，并在仓库的 `desktop` 目录运行：

```sh
uv python install 3.12
npm ci
npm run package
```

安装包输出到 `desktop/release/`。macOS 本机试用可通过 `npm run package -- --mac -c.mac.identity=-` 生成临时签名的 DMG。公开分发时，macOS 安装包应使用 Developer ID 签名并公证，Windows 安装包可以配置代码签名。本机开发可先运行 `npm run engine`，再运行 `npm start`。

## GitHub Actions

手动运行 **Desktop installers**，可分别构建 Apple Silicon、Intel Mac 的 DMG 和 Windows x64 的 EXE。构建结果在该次运行的 **Artifacts** 中下载。要提供持久的下载入口，可以将完成签名和验证的安装包上传为 GitHub Release 附件。
