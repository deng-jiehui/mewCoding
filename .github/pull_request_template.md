## 需求背景

- 关联 Issue / 需求编号：
- 目标与预期行为：

## 变更范围

- [ ] Python 引擎（src/mewcode）
- [ ] Electron / TypeScript 桌面端（desktop）
- [ ] 工具权限 / 路径沙箱
- [ ] 进程管理 / Run / Session 生命周期
- [ ] MCP
- [ ] Worktree
- [ ] 评测 / 自进化
- [ ] CI / 构建 / 发布
- [ ] 文档

## 实现说明

说明主要设计、关键实现和兼容性影响：

## 测试结果

- [ ] Python 单元测试通过
- [ ] Python 集成测试通过
- [ ] 桌面端 TypeScript 检查通过
- [ ] 桌面端构建通过
- [ ] 已覆盖失败、异常和边界场景（如适用）

本地执行的命令及结果：

```text
# 例如
python -m pytest -q
cd desktop && npm ci && npm run check && npm run build
```

## 风险与安全检查

- [ ] 未提交 API Key、Token、密码或其他秘密
- [ ] 未削弱工具权限、命令隔离或路径沙箱
- [ ] 已考虑子进程、后台任务和资源清理
- [ ] 已考虑 MCP / 外部服务失败场景
- [ ] 已考虑配置与旧版本兼容性

风险说明：

## 审核重点

希望 Reviewer 特别检查的文件、逻辑或风险：

## 发布与回滚

是否需要迁移、配置变更、发布步骤或回滚措施：
