# 编程协同与网页后端验收记录

2026-12-26 在 `origin/w2/execution-model` 的 `ddaeb67` 上开发。Python 功能代码验收到 `db02c0b`。下面分开记录可重复的回归、真实服务冒烟和需要部署端继续核查的内容。

后续模型对照、调用上限、复判记录和未解决问题见[长任务实测记录](long-horizon-results.md)。本页记录早期的服务和接口验收，不合并统计。

## 本地回归

| 环境 | 结果 | 说明 |
| --- | ---: | --- |
| Windows，Python 3.11.15、3.13.5、3.14.3 | 各 847 通过，6 跳过 | 跳过 4 个 POSIX 进程组、2 个 macOS Seatbelt 用例 |
| Linux 容器，Python 3.12 | 851 通过，2 跳过 | 禁网运行，跳过 2 个 macOS Seatbelt 用例 |
| Windows，Python 3.13.5，配置独立 PostgreSQL 19 | 104 通过 | 运行 `tests/web`，读取测试数据库变量的集成用例连接 PostgreSQL，纯逻辑和模拟上游用例仍按原方式运行 |
| 桌面工程 | `npm run check` 通过 | TypeScript 类型检查，未打包或在 macOS 运行 |
| Python wheel | 36 个已安装包依赖检查通过 | 独立虚拟环境安装 Web 扩展，确认入口、OpenAPI 与外部检索 |
| 静态检查 | 新增 Python 文件通过 Ruff | 修改的既有文件与基线逐文件比较，修改前后各有 76 个提示，没有新增提示 |

各全量运行有 1 条 Starlette TestClient 使用 httpx 的弃用警告。基线 Windows 有 20 个失败，涉及命令引号、中文输出、缺少系统沙箱时运行测试脚本等。修正 Windows 直接执行的引号和输出编码，仅在受控测试子进程中按需关闭命令隔离。生产默认仍要求隔离后端。

### 复测命令

使用独立虚拟环境，Python 至少 3.11。测试会创建临时项目和回环 HTTP 服务。`MEW_TEST_DATABASE_URL` 只应指向独立的可写测试库，不设置时使用临时 SQLite。

```powershell
python -m pip install -e ".[dev,evaluation,web]"
python -m pytest -q -rs --tb=short
python -m pytest -q tests/test_cli_adaptation.py tests/test_auto_coordination.py
python -m pytest -q tests/web

docker build --target test -t mewcode-local-test -f deploy/web.Dockerfile .
docker run --rm --init --network none mewcode-local-test
```

## 编程工作流

- [跨进程回归](../tests/test_cli_adaptation.py)启动五个真实 CLI 进程。模型使用可控的本地流式响应，读写文件、执行验证、SQLite 和权限判断使用项目代码。前两轮形成观察与候选，第三轮成功后启用，第四轮首次带入经验。第四轮故意写错后真实检查先失败再通过。第五轮返修后仍失败，得到 `verification_failed` 并回退经验。
- 独立本地 Qwen3-0.6B 在两个文件中检查 GET/POST 和 GET/GET 两种组合，主模型均判断正确。小模型的子任务曾给出无法核对的引用，被过滤后主模型依靠实际读文件片段完成判断。该检查没有证明自动分工优于单智能体。
- 经验只在当前技能版本和目录内生效。流程会从已验证操作中归纳有限的步骤和恢复建议，未进行权重训练或自由改写技能脚本。第三个不同输入仍可能和前两题很相似。尚无独立 SWE-bench 对照分数。使用方法见[编程协同和自适应技能](adaptive-coding.md)。

## 真实网络与模型

**检索排序**使用相同的 8 份 SearXNG 实网返回结果回放，预先为每道问题指定一个目标站点，向上游仅发送问题。旧版首位命中 5/8、前三 7/8。调整后首位 7/8、前三 8/8。独立环境安装 wheel 后，通过应用测试客户端和实际 SearXNG 再次联网检索，首位 7/8、前三 8/8、MRR@6 为 0.938。该指标是前六位内目标首次出现位置的倒数均值，未命中计零。

| 检索主题 | 预设域名 | wheel 联网排名 |
| --- | --- | ---: |
| Python TaskGroup 文档 | `docs.python.org` | 1 |
| 国家博物馆开放时间 | `chnmuseum.cn` | 1 |
| NASA Artemis II | `nasa.gov` | 1 |
| 北京故宫博物院开放时间 | `dpm.org.cn` | 2 |
| Django QuerySet | `docs.djangoproject.com` | 1 |
| 上海图书馆 | `library.sh.cn` | 1 |
| PostgreSQL JSON 函数 | `postgresql.org` | 1 |
| ESA Hera 任务 | `esa.int` | 1 |

这批题用于诊断和调整排序，没有做盲测。结果反映目标网页是否被召回，不代表答案准确率。上游排名随时间和地区变化。每个查询都有一个上游未响应，后端标注覆盖可能不完整。

**服务联调**使用独立测试账号、临时数据库及本地模型适配器。

- 真实 Uvicorn 和 PostgreSQL 上，Qwen3-0.6B 通过普通对话、SSE 增量、跨会话中文偏好检查。通过 GitHub 和维基百科，内置 3 道题的答案及实际引用摘录同时命中预期信息，包括 FastAPI 开发语言的中英文问题和紫禁城始建年份。
- 另以真实 SearXNG 限定官网范围，配合进程内本地模型适配器检查两道博物馆时间、Python 功能引入版本和 ESA 任务共 4 道题。都返回了带引用的答案，其中一题发生引用纠正。未逐句独立评定所有事实。
- SmolVLM-256M-Instruct 正确区分红、绿、蓝纯色样本，历史记录没有保留图片编码。纯色冒烟不覆盖复杂图像、OCR 或图表理解能力。
- Compose 启动了 Web、PostgreSQL 16 和可选的 SearXNG。健康检查、无凭证 401、身份能力查询与实际数据库配额记录通过。仅用聚合搜索时遇到过一个上游不可用、另一个超时，搜索返回空结果和故障提示。启用多源后，同样的故障下仍返回 GitHub 和百科证据。将聚合引擎的请求超时由 5 秒调到 8 秒后，单源复测在 20 个结果中将 Python 官方文档排在第一位，状态为 `partial`。一次成功不能排除网络再次超时。

## 后续实网复测

编程端和网页后端已用同一个真实检索接口联调。另按精确网址核验 8 个中英文页面，单独检查正文补读、站点限制、错误提示和引用依据。联调包含限流与部分故障，详情见[联网检索与正文证据](long-horizon-results.md#联网检索与正文证据)。

## 部署前的边界

[Web 接入文档](web-assistant.md)提供真实服务检查命令。`--sites`、`--questions`、`--vision` 分别验证网页覆盖、带证据问答和图片。可按部署情况单独启用，外部服务可能按量计费。商用搜索源使用 HTTP 协议替身验证，未接入付费账号。JWT 用本地测试密钥对真实签名和验证，未接入生产身份平台。未执行生产级压测、长期运行、跨地域故障切换或多租户渗透测试。发布前应在实际网关、模型、检索源和数据策略下复测。
