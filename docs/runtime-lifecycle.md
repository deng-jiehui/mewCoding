# MewCode 运行时生命周期

[W1 工作记录与使用说明](../requirement/W1-runtime-lifecycle.md)

## 谁负责回收资源

```text
Session
├─ SessionContext ─ ProcessManager（按 run_id 分组）、笔记更新、启动清扫
├─ BackgroundManager ─ 直接派发或从前台接管的子 Agent
├─ MCP 会话 ─ stdio 服务进程、stdout / stderr 读取、待回复请求
├─ HookEngine ─ 异步 Hook
└─ Run A / Run B …（每次执行使用新的 RunContext）
   ├─ Provider 流、工具调用与对应的权限请求
   ├─ 只读工具批次 ─ TaskGroup
   ├─ run_command ─ 当前 Run 的命令进程组
   └─ 前台子 Agent ─ 独立 Run，可将等待和停止职责移交后台
```

[AgentLoop](../src/mewcode/agent/loop.py) 每次启动都创建 [RunContext](../src/mewcode/runtime/__init__.py)。子 Agent 共享父任务的 Session，使用独立的工具上下文和运行编号。工作目录以调用时的 `ToolContext.cwd` 为准。

```text
Run   created → active ┬→ completed
                       ├→ failed
                       └→ cancelling → cancelled

后台  running ┬→ done
             ├→ failed
             └→ cancelling → cancelled
```

## 取消如何传递

1. **执行中断**　UI 取消消费任务。Provider 流关闭，工具层清理后继续传播 `CancelledError`。只读工具的普通错误会转为单项结果，未捕获异常会使同批任务一起收尾。AgentLoop 补齐中断记录，关闭 Run 后发布 `AgentDone("cancelled")`。
2. **进程回收**　[ProcessManager](../src/mewcode/runtime/process.py) 在事件循环首次让出控制前登记命令任务，覆盖等待系统返回进程句柄的时间。关闭时先停止接收新命令，并发关闭者等待同一次清理。[进程执行器](../src/mewcode/tools/process.py) 保留启动和管道读取任务。POSIX 独立进程组先收 SIGTERM，150 毫秒后对残留成员发 SIGKILL，随后等待退出并排空输出。主动脱离组的进程不在此保证内。Windows 沿用现有进程终止路径。
3. **前后台交接**　[AgentTool](../src/mewcode/subagent/tool.py) 在接管前负责取消并等待子任务。接管成功后，[BackgroundManager](../src/mewcode/subagent/manager.py) 在完成回调中发布终态。主任务正常结束前仍等委派写入完成再执行验证。取消等待不会取消已接管任务。会话退出时后台任务超过 2 秒仍未结束会记录任务 ID。
4. **会话退出**　终端和桌面端回收权限请求、会话任务和后台子 Agent。异步 Hook 由 HookEngine 管理。[MCP 传输层](../src/mewcode/mcp/transport.py) 结束待响应请求，等待读写任务退出，再回收服务进程。取消单个请求不关闭共享连接。

## 子 Agent 的结果

[AgentRunResult](../src/mewcode/subagent/runner.py) 保存 `status`、`output`、`usage`、`error` 和原始 `stop_reason`。

| 停止原因 | 结构化状态 | 后台列表 |
| --- | --- | --- |
| 正常结束 | `completed` | `done` |
| 用户取消 | `cancelled` | `cancelled` |
| 达到轮次上限或连续未知工具 | `max_iterations` / `unknown_tool` | `failed` |
| 模型异常、截断或执行异常 | `failed` | `failed` |

[WorktreeManager](../src/mewcode/worktree/manager.py) 在正常完成后检查目录。未提交改动、状态查询失败或移除失败都会保留目录。取消及失败路径直接报告位置，后续清扫仍会检查目录状态。

## 本地复测

在工作区根目录、已安装开发及评测依赖的 Python 环境运行全量测试。桌面检查需要先安装桌面依赖。

```sh
python -m pytest -q
(cd desktop && npm run check)
```

可单独运行 [进程竞态测试](../tests/test_runtime_process.py)、[Agent 循环测试](../tests/test_agent_loop.py)、[后台接管测试](../tests/test_subagent_tool.py)、[MCP 传输测试](../tests/test_mcp_transport.py) 和 [Worktree 保留测试](../tests/test_worktree_tool.py)。本次运行出现 pytest-asyncio 默认作用域和 Starlette 测试客户端的弃用提示。
