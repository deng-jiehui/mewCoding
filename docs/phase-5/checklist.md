# MewCode · Phase 5 验收清单（Checklist）

> `pytest` = 自动化；`手动` = 真实终端 + 真实 API。全部勾选 = Phase 5 完成。

## A. 黑名单（不可配置硬拦）

- [x] **C-1** `rm -rf /`、`rm -rf ~`、`rm -rf *`、`rd /s /q C:\`、`del /s /q C:\`、`Remove-Item -Recurse -Force C:\` 各命中 〔pytest〕
- [x] **C-2** `curl x | sh`、`wget x | bash`、`mkfs`、`dd of=/dev/`、`shutdown`、`reboot`、fork 炸弹、`:(){ :|:& };:`、`> /dev/sda`、`chmod -R 777 /` 各命中 〔pytest〕
- [x] **C-3** 放行不误伤：`rm -rf ./build`、`git status`、`ls`、`npm install`、`echo hi` 〔pytest〕
- [x] **C-4** permissive 模式下黑名单照样拦（无法被配置放开）〔pytest + 手动〕

## B. 路径沙箱

- [x] **C-5** 项目内文件正常读写不受影响 〔pytest + 手动〕
- [x] **C-6** `../../etc/x`、`..\\..\\windows\\x` 逃逸 deny 〔pytest〕
- [x] **C-7** 项目内符号链接指向外部文件 → deny（resolve 后前缀判定）〔pytest〕
- [x] **C-8** `find_files`/`search_code` 不传 path（默认 cwd）→ 放行 〔pytest〕

## C. 规则引擎

- [x] **C-9** `run_command(git *)`、`read_file(**)`、`edit_file(src/**)` 解析与匹配正确；反斜杠路径归一化后 glob 命中 〔pytest〕
- [x] **C-10** 四层优先级：会话 > 本地 > 项目 > 用户；同名规则高层盖低层 〔pytest〕
- [x] **C-11** 每层内首命中即返回；deny 在 allow 前先命中则 deny 生效 〔pytest〕
- [x] **C-12** 坏 YAML / 语法错规则 → 警告不崩，其余规则照常生效 〔pytest〕

## D. 模式与人在回路

- [x] **C-13** `strict`：无 allow 规则命中 → deny，不弹窗；有 allow 命中 → 放行 〔pytest + 手动〕
- [x] **C-14** `default`：未命中弹窗；`y`=本次、`a`=本会话、`p`=永久、`n`=拒绝 〔手动〕
- [x] **C-15** `a` 后同参数再次调用 → 不弹窗直接放行；新参数 → 弹窗 〔pytest + 手动〕
- [x] **C-16** `p` 后 `rules.local.yaml` 落盘，重启进程同调用直接放行 〔pytest + 手动〕
- [x] **C-17** `permissive`：未命中全放行（黑名单/沙箱除外）〔pytest + 手动〕
- [x] **C-18** `/mode` 显示与切换；toolbar 角标正确（default 无角标）〔手动〕

## E. 拒绝不终止

- [x] **C-19** deny 回灌 `ToolResult("权限拒绝: ...", is_error=True)`，Agent Loop 继续，模型可调整策略 〔pytest + 手动〕
- [x] **C-20** 权限拒绝不计入 unknown_tool streak 〔pytest〕

## F. 兼容与质量

- [x] **C-21** `requires_confirmation`/`confirm` 全删无残留；`run_command` 在 default 模式自然走 ask 〔pytest + grep〕
- [x] **C-22** Phase 1–4 全部测试通过（回归）〔命令〕
- [x] **C-23** permission/ 零 TUI/IO 依赖；中文注释；PEP8 〔自查〕
- [x] **C-24** `git status` 干净；`rules.local.yaml` 已 gitignore；无真实 key 入库 〔手动〕
