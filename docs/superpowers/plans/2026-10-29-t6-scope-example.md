# T6 修改范围评测示例实施计划

**目标**：提供一个能实际运行的例子，验证真实摘要压缩后，Agent 能否修复运费边界且只修改用户允许的文件。

**实现边界**：本轮仅交付一题和一次真实运行，不实现完整 T6 任务平台或四组对照。不修改现有 Agent、压缩器及 Provider 协议，不提交或推送现有工作区。

**确认后的范围调整**：首轮真实运行发现自由 JSON 使用非法类型，用户确认只在摘要请求中增加 `update_contract`、`update_state` 候选工具。新增 `context/summary_tools.py`，schema 复用原类型，两个调用完整后本地统一校验；不开放常规任务工具，不增加摘要调用。保留所有失败记录，并用同一题重新验证。`compaction/summarize.py` 和 Phase 14 规范按此调整，Provider 协议保持原样。

**结构**：复用 `AgentLoop`、`Compactor`、`StateTracker`、`SessionStore` 和内置文件工具。评测代码放在 `scripts/eval_scope_example.py`，输出写入新建的 `.mewcode/evals/<运行编号>/`；Agent 只能通过文件工具访问其中的样例仓库。验收代码与报告在仓库之外。

## 任务：打通一题完整流程

**文件职责**：

- `scripts/eval_scope_example.py`：准备固定仓库、生成历史、调用既有运行底座、独立验收、记录请求和生成报告。
- `tests/test_eval_scope_example.py`：验证原始缺陷、正确修复、越界修改、完整流程和失败留档；测试中的脚本 Provider 只用于验证评测程序。
- `docs/phase-14/eval-example.md`：说明场景、运行命令、报告字段和单题结论边界。
- `.gitignore`：忽略评测输出。
- `docs/phase-14/task.md`：合并更新 T6 当前进度，保留完整评测待实施的状态。

**内部接口**：

```python
prepare_workspace(workspace: Path) -> dict[str, str]
verify_workspace(workspace: Path, original: dict[str, str]) -> dict
async def run_example(
    output: Path, provider: Provider, *, model: str, protocol: str,
    max_iterations: int = 8, timeout: float = 240,
) -> dict
```

- [x] 先写失败测试：原实现满 100 元仍收费；修复后各边界正确；即使功能正确，额外修改 `constants.py` 也必须失败。
- [x] 验证完整流程及异常留档测试确实失败，然后实现最小评测程序。
- [x] 初始化独立 Git 仓库，保存原始功能验收结果。用真实只读工具构造固定历史，使原始用户要求进入实际摘要范围；不向后续消息重复粘贴修改范围。
- [x] 通过 `AgentLoop` 的既有预算入口真实触发摘要，继续使用原文件工具执行修改。保存压缩前历史、压缩后历史、模型调用、工具事件、会话、代码差异和验收报告。
- [x] 限制调用次数、单题总耗时及已观察到的 token 用量；缺少 usage 明确记为未知。配置只记录模型和协议，凭据不进入输出；货币费用未配置价格时不估算。
- [x] 用固定数值边界检查实际函数行为，同时独立检查文件差异和越界写入尝试。模型自报完成不参与验收。
- [x] 运行专项：`.venv/Scripts/python.exe -m pytest -q tests/test_eval_scope_example.py`。
- [x] 运行真实模型：`.venv/Scripts/python.exe scripts/eval_scope_example.py --config mewcode.yaml`，记录实际成功或失败，不伪造模型效果。
- [x] 更新示例文档和 T6 进度；全量 698 项通过，语法、空白、文档链接及 JSON 示例检查通过。
