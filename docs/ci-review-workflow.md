# MewCode PR 自动审核与测试流程

## 当前仓库约定

- 默认分支：\`master\`（这是仓库当前 GitHub 设置，不是 \`main\`）。
- 功能分支：\`feature/<需求或主题>\`。
- 合并方向：\`feature/* -> master\`。
- 项目组成：Python 3.11+ 引擎（\`src/mewcode\`）和 Electron + TypeScript 桌面端（\`desktop\`）。

如果以后把默认分支从 \`master\` 改名为 \`main\`，需要同步修改本文件、\`.github/workflows/ci.yml\`、\`.github/workflows/security.yml\` 和 \`.coderabbit.yaml\` 中的目标分支。

## 自动检查

### CI

\`.github/workflows/ci.yml\` 在以下事件触发：

- PR 目标分支为 \`master\`；
- Push 到 \`master\` 或 \`feature/**\`；
- 手动运行 workflow。

CI 包含：

1. Python 单元测试：\`pytest -m "not integration"\`，在 Ubuntu、macOS、Windows 运行。
2. Python 集成测试：\`pytest -m integration\`，在 Ubuntu、macOS、Windows 运行。
3. 桌面端 TypeScript 检查：\`npm run check\`。
4. 桌面端构建验证：\`npm run build\`。
5. 汇总 Job：\`CI Success\`。任何必需 Job 失败或取消，汇总检查都会失败。

集成测试通过 pytest marker 分类。当前标记为 integration 的模块包括 HTTP 评测入口、MCP transport 和真实子进程生命周期测试。新增集成测试时，请添加 \`@pytest.mark.integration\`，或在模块级设置 \`pytestmark = pytest.mark.integration\`。

本地完整运行：

\`\`\`bash
python -m pip install -e ".[dev,evaluation]"
python -m pytest -q

cd desktop
npm ci
npm run check
npm run build
\`\`\`

### 依赖安全检查

\`.github/workflows/security.yml\` 在 PR 和功能分支 Push 时运行两类审计：

- Python：在隔离虚拟环境安装项目依赖和 \`pip-audit\`，检查当前解析到的 Python 依赖是否存在已知漏洞。
- Electron 桌面端：根据 \`desktop/package-lock.json\` 执行 \`npm audit --audit-level=high\`。

汇总必需检查名称为 \`Security Audit\`。High / Critical 级别依赖漏洞会阻断检查。

说明：仓库已启用 GitHub Dependency Graph，但 GitHub Dependency Review Action 在当前仓库的 Actions Token 下持续返回 403（即使启用 Dependency Graph 后重跑仍然如此）。为避免一个无法访问的 API 让 PR 安全检查失效，本流程先采用 \`pip-audit\` 和 \`npm audit\` 直接检查项目依赖。GitHub Dependency Graph 仍可用于查看依赖关系；后续可以再排查 Dependency Review API 的授权问题。

## AI Code Review

根目录的 \`.coderabbit.yaml\` 为 CodeRabbit 提供中文审核要求，并针对 Python 引擎、Electron 桌面端、测试和 GitHub Actions 定义重点。

还需要在 GitHub 安装并授权 CodeRabbit App：

https://github.com/apps/coderabbitai

安装后，CodeRabbit 会对目标分支为 \`master\` 的 PR 自动审核。AI 审核是建议和风险提示，不代替自动测试，也不代替人工批准。配置中的 \`request_changes_workflow: false\` 是有意设置，避免把 AI 的自动 Review 状态误当作最终人工决定。

## 必须在 GitHub 网页手动设置的合并保护

仓库当前没有已配置的 Rulesets。配置文件不能替代 GitHub 仓库设置。请进入：

\`Settings -> Rules -> Rulesets -> New branch ruleset\`

目标分支选择 \`master\`，建议启用：

- Require a pull request before merging；
- Require approvals：至少 1；
- Dismiss stale pull request approvals when new commits are pushed；
- Require conversation resolution；
- Require status checks to pass before merging：
  - \`CI Success\`
  - \`Security Audit\`
- Block force pushes；
- Restrict deletions；
- 不允许随意绕过规则（按团队管理员策略配置）。

先让本分支的 PR 至少运行一次，等 GitHub 生成对应的 Check，再把它们加入 Required status checks。

### 人工审批的前提

PR 作者不能批准自己的 PR。因此，如果由仓库所有者本人创建 PR，必须有另一位拥有仓库写入权限的协作者进行批准，才能满足“至少 1 人批准”。如果仓库目前只有一个可写账号，需要先添加可信 Reviewer；否则启用一票审批会导致本人创建的 PR 无法合并。

目前没有在 \`CODEOWNERS\` 中写入未经确认的团队或个人。确认实际 Reviewer / Team 后，再增加路径负责人规则。

## 合并策略

- 自动测试失败：禁止合并，修复后重新 Push。
- 安全审计失败：先评估并升级或替换存在漏洞的依赖，不应跳过检查。
- AI 提出问题：开发者评估并修复或说明不采纳的理由。
- AI 没有发现问题：不代表代码必然正确。
- 人工 Reviewer 批准且必需检查通过后，才允许合并。
- 建议使用 Squash merge，保持主分支提交历史清晰（可在仓库设置中启用）。
