# 通用网页助手后端

使用 FastAPI 提供 REST 和 SSE 接口，SQLite 可单机试用，PostgreSQL 支持多进程共享。服务独立运行，不加载本地编程助手的命令、文件工具、MCP、项目指令、技能脚本或对话。默认不读取本地编程助手配置。网页端只需要用户访问令牌。服务没有内置聊天页面，`/docs` 提供交互式接口文档。

## 先跑一次搜索

在项目目录的 PowerShell 中执行。无模型密钥也能使用免密的百科和代码库检索。以下示例生成临时访问令牌，不会修改其他进程的环境。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[web]"
$token = .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
$env:MEW_WEB_CREDENTIALS = ConvertTo-Json -InputObject @(@{token=$token;tenant="demo";user="alice"}) -Compress
$env:MEW_WEB_PUBLIC_SEARCH = "true"
$env:MEW_WEB_PORT = "8080"
```

在本机启动前，如需聊天和识图，设置以下服务器环境变量。模型服务应兼容 `POST {MEW_WEB_MODEL_URL}/chat/completions`。如使用本地、无需鉴权的模型可省略模型密钥。模型名称应使用实际服务提供的名称。

```powershell
$env:MEW_WEB_MODEL_URL = "https://api.openai.com/v1"
$env:MEW_WEB_MODEL = "替换为文本模型名称"
$env:MEW_WEB_VISION_MODEL = "替换为支持图片输入的模型名称"
$env:MEW_WEB_MODEL_KEY = $env:OPENAI_API_KEY
# 按需启用真正的网页搜索源
$env:MEW_WEB_TAVILY_KEY = $env:TAVILY_API_KEY
$env:MEW_WEB_BRAVE_KEY = $env:BRAVE_SEARCH_API_KEY
# 模型不支持工具调用时设为 false，明确要求检索的提问会先搜后答
$env:MEW_WEB_TOOL_CALLING = "true"
```

也可以复用可信服务器上已有的项目网关。明确设置 `MEW_WEB_MODEL_CONFIG` 的绝对路径，服务启动时读取 OpenAI 兼容地址、密钥和文本模型名。它不会查找仓库中的配置。请勿把路径指向租户可写目录。`MEW_WEB_MODEL` 可单独覆盖文本模型名，识图须另设 `MEW_WEB_VISION_MODEL`。服务拒绝同时设置配置文件和非空的 `MEW_WEB_MODEL_URL` 或 `MEW_WEB_MODEL_KEY`，以免向另一个地址发送密钥。

```powershell
# 在新终端中使用自己控制的文件，保留上方的用户凭证和检索设置
$env:MEW_WEB_MODEL_CONFIG = (Resolve-Path -LiteralPath ".\mewcode.yaml").Path
$env:MEW_WEB_VISION_MODEL = "替换为网关上的视觉模型名"
```

命令行也可以显式指定同一份可信文件。`mewcode-web --config .\mewcode.yaml --port 8080` 只在本机监听，`--config` 优先于 `MEW_WEB_MODEL_CONFIG`，相对路径按启动目录解析。访问凭证和视觉模型仍按上述环境变量分别配置。`--help` 可以离线查看参数。

**本机开发**可选用以下后台启动方式，保留当前终端的 `$token`。也可直接前台运行 `.\.venv\Scripts\mewcode-web.exe`，按 Ctrl+C 结束。

```powershell
$job = Start-Process -FilePath ".\.venv\Scripts\mewcode-web.exe" -WindowStyle Hidden -PassThru
$base = "http://127.0.0.1:$env:MEW_WEB_PORT"
Start-Sleep -Seconds 3
$headers = @{Authorization="Bearer $token"}
Invoke-RestMethod "$base/healthz"
Invoke-RestMethod "$base/v1/capabilities" -Headers $headers
$payload = @{queries=@("FastAPI");topic="code";depth="deep";limit=3} | ConvertTo-Json
$report = Invoke-RestMethod "$base/v1/search" -Method Post -Headers $headers -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes($payload))
$report.sources | Format-Table id, title, host, kind
$report.warnings
```

启动需要几秒。默认数据文件为 `~/.mewcode-web.db`。自有 PostgreSQL 设置 `MEW_WEB_DATABASE_URL=postgresql+psycopg://用户:编码后的密码@主机:5432/数据库名`。首次单实例启动会建表，后续变更请先备份并执行迁移。`/healthz` 反映进程存活，`/v1/capabilities` 反映配置情况，二者都不证明上游模型或检索服务可用。

### 使用 Docker Compose

也可沿用上面的令牌与服务器配置，以容器方式代替本机启动。镜像内使用非 root 用户，Web 端口只绑定宿主机回环地址。数据库使用独立命名卷，不映射宿主端口。首次生成的数据库口令应由部署端安全保存，之后沿用同一口令，示例用十六进制避免 URL 转义问题。

```powershell
$env:MEW_WEB_DB_PASSWORD = [guid]::NewGuid().ToString("N")
docker compose -f compose.web.yaml up -d --build --wait
docker compose -f compose.web.yaml ps
```

停止可用 `docker compose -f compose.web.yaml down`，保留数据卷。`MEW_WEB_PYTHON_IMAGE` 可指定已信任的 Python 3.12 slim 基础镜像。容器内的 `127.0.0.1` 指向容器本身，外部上游需使用可达的 HTTPS 地址。生产还需部署 TLS 网关、密钥管理、备份、监控与网络出口策略。示例数据库账号适合开发验证，生产使用单独的建表账号和受限的业务账号。

### 同时启动通用网页检索

没有现成检索服务时可选用[随附的聚合搜索配置](../compose.search.yaml)。在上面的容器启动步骤中改用下面的命令。数据库密码、身份配置和模型配置仍由环境提供。

```powershell
$env:MEW_WEB_SEARCH_SECRET = [guid]::NewGuid().ToString("N")
docker compose -f compose.web.yaml -f compose.search.yaml up -d --build --wait
docker compose -f compose.web.yaml -f compose.search.yaml ps
```

该选项用固定镜像摘要启动 [SearXNG](https://docs.searxng.org/admin/installation-docker.html)，共享 Web 容器的网络命名空间，只监听其中的 `127.0.0.1:8081`。搜索配置只读，缓存放在内存盘，不对宿主开放搜索端口。后端会通过该实例请求[多个公开引擎](https://docs.searxng.org/dev/search_api.html)，查询词会发往上游。该选项覆盖 `MEW_WEB_SEARXNG_URL`，其他已配置源仍会同时查询。受地区、网络和限流影响，部分上游可能无法应答。聚合引擎的上游请求超时为 8 秒。上游全部失败时会返回空证据和故障提示。需要在上游不可用时保留百科和项目库覆盖，可以同时设置 `MEW_WEB_PUBLIC_SEARCH=true`。健康检查只证明进程可用，可用下方 `--sites` 实测覆盖。停止时使用相同的两个 `-f` 参数和 `down`。

如需限定 SearXNG 使用的服务，可以在启动、状态检查和停止命令中都追加第三份 Compose 文件。该选项用 [keep_only 配置](https://docs.searxng.org/admin/settings/settings.html) 固定普通网页源 Yahoo 和 Mwmbl，新闻源为 Bing News 和 Wikinews。只在允许向这些站点发送搜索词时选用。实际可用性受地域、语言、上游策略和查询类型影响。它不关闭在助手后端单独配置的百科、GitHub 或商业搜索源。

```powershell
docker compose -f compose.web.yaml -f compose.search.yaml -f compose.search.selected.yaml up -d --build --wait
```

## 连接通用网页索引

要检索公开网页，可以启动 [SearXNG 聚合服务](#同时启动通用网页检索)，或设置 Tavily、Brave、DeepSeek 其中之一。`MEW_WEB_PUBLIC_SEARCH=true` 只启用中英文维基百科和 GitHub，单独使用时覆盖有限。多种来源同时开启时会向这些服务并发发送查询。接口只使用已配置的服务，没有内置网页答案库。

每次 `POST /v1/search` 都执行一次新的检索流程。`retrieved_at` 是本次检索时间，`published` 是上游报告的发布日期，可能为空。搜索引擎本身有索引延迟和缓存。接口不会根据标题推断文章日期，也不保证触达刚发布的页面。

```powershell
$env:MEW_WEB_BASE_URL = "http://127.0.0.1:8080"
$env:MEW_WEB_USER_TOKEN = $token
$headers = @{Authorization = "Bearer $token"}
$body = @{queries=@("Python tomllib added in version", "MDN HTTP status code 429"); depth="deep"; limit=6} | ConvertTo-Json
$batch = Invoke-RestMethod -Method Post -Uri "$env:MEW_WEB_BASE_URL/v1/search" -Headers $headers -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes($body))
$batch.retrieved_at
$batch.attempts | Format-Table engine, index, status, returned, unavailable
$batch.sources | Format-Table id, host, url, matched, published
$batch.reads
$batch.links
$batch.uncovered
$batch.warnings
```

### 检索近期报道

`topic: news` 使用已经配置的新闻搜索服务。新闻不从百科或代码仓库补足。后端先过滤无日期、未来日期、超过 `freshness` 时段的结果，同等相关时提高较新材料的排名。带时区的时间按 UTC 折算日期，再按日历日相差天数过滤。`day/week/month/year` 上限分别为 1、7、31、366 天，不能当作精确的滚动小时数。上游日期可能是更新时间。核实事件时间仍需查看正文。没有近期证据时，不能据此推断事件没有发生。明确的“近一周新闻”会保留检索窗口，接口中显式指定的选项优先。

如需补充机构的一手公报，在启动后端前设置 `MEW_WEB_NEWS_FEEDS`。下面的链接来自 [NASA 订阅目录](https://www.nasa.gov/rss-feeds/)和[香港政府新闻公报](https://data.gov.hk/sc-data/dataset/hk-isd-gnmis-gnmis/resource/70d46d9a-659e-4ee9-9e19-28b62e1e6882)。

```powershell
$env:MEW_WEB_NEWS_FEEDS = "https://www.nasa.gov/feed/,https://www.info.gov.hk/gia/rss/general_zh.xml"
```

按上文启动服务并设置用户令牌后，执行下面的检索。

```powershell
$body = @{queries=@("space station", "醫院"); topic="news"; freshness="week"; depth="deep"; limit=6} | ConvertTo-Json
$news = Invoke-RestMethod -Method Post -Uri "$env:MEW_WEB_BASE_URL/v1/search" -Headers $headers -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes($body))
$news.attempts | Format-Table engine,status,returned
$news.sources | Format-Table id,host,published,matched,url
$news.uncovered
$news.guidance
```

每次检索都会联网。每个可用订阅源只请求一次，所有子问题共用，按 `rss1` 等编号计入 `calls`。`returned` 是请求所得内容在本地匹配主题后的条数，最终还要核对日期、域名和摘要。`matched` 标出每条来源对应的子问题。仅从该订阅源取回时，站点看不到问题。若同时启用其他索引，问题仍会发给相应索引。

只在服务端配置至多四个可信的公开 HTTPS 地址，不使用带凭证、查询串或片段的地址。部署时应限制出站目标并更新 Python 及其 XML 解析器，参见 [Python 的 XML 安全说明](https://docs.python.org/3/library/xml.html#xml-security)。适配器要求 UTF-8 的 [RSS 2.0](https://www.rssboard.org/rss-specification) 和未压缩响应，最大 1 MiB，只检查前 150 个字段完整的条目，要求同主机 HTTPS 链接和有内容的摘要。它拒绝重定向和文档类型声明，不跟随文章链接。单站订阅只覆盖近期发布的一部分文章，不自动转换简繁体。

### 编程端复用同一后端

命令行和桌面版可在当前配置文件中选择下方提供方。将 `MEW_WEB_BASE_URL` 和 `MEW_WEB_USER_TOKEN` 传给编程端进程，分别为服务根地址和当前用户访问令牌。地址只接受 HTTPS 或回环 HTTP。后端令牌不会转发到聚合搜索或语言模型。配置文件不能指定此提供方的访问地址或令牌。

```yaml
web_search:
  provider: mewcode
```

编程端 `web_search` 经过原有权限和技能白名单检查。它接收一条 `query`，可以指定 `max_results`、`domains`、`topic`、`freshness` 和 `depth`。工具仅向 `/v1/search` 提交公开检索问题和这些选项，不提交文件、对话历史或图片。返回 `results` 内的标题、网址、摘录、检索源和证据编号，保留 `attempts`、`warnings` 与 `guidance`。模型应优先根据实际摘录引用来源。查询本身仍会发给外部服务，请勿在公开关键词中包含项目秘密。

### 识别搜索故障和回答缺口

`/v1/chat` 及流式最终响应中的 `model_calls` 是本轮发起的模型请求数，`search_calls` 是直接发给搜索或正文服务的请求数。检索失败、找不到证据且无法继续追查时，服务会返回说明，不再发起无依据的生成。HTTP 200 仅表示服务返回了结果。前端还应读取 `search_status` 和实际引用。旧对话中未知状态为 `unknown`，未知模型次数为 `null`。

| search_status | 含义 |
| --- | --- |
| `not_used` | 未进行外部检索 |
| `not_configured` | 没有为此次请求配置适用来源 |
| `unavailable` | 本次尝试的检索源全部失败 |
| `empty` | 至少一次检索成功，但无可用来源 |
| `links_only` | 只有入口链接 |
| `partial` | 有可用证据，部分上游失败或部分子问题没有新证据 |
| `evidence` | 取得证据，未报告上述缺口 |

即使为 `evidence`，也要核对 `citations`、`warnings` 和回答本身。检索有证据与引用审核通过是两个独立条件。

显式选择 `search=required`、指定域名且要求 `depth=deep` 的通用问题，以及对会话中已引用公开主体的明确追问，通过公开问句检查后可以先查再答。首批使用用户限定的范围，模型仍可在剩余额度内根据证据补查。图片不参与此快捷路径。跨会话不会沿用主体，私人内容和无法安全拆开的材料也不能作为整段搜索词直接发送。截断的普通文本或拒答不会成为新的联网依据。

### 思考模型和短输出限制

`MEW_WEB_MAX_OUTPUT_TOKENS` 由服务运营者设置，可选范围为 64 至 3,072，默认仍为 3,072。聊天请求不能修改这项配置。某些推理模型的思考和可见答复共用同一输出上限。模型接口返回 HTTP 200 且终止原因为 `length` 时，应用仍可能没有一条完整答复。

本机回环地址的 Qwen3 系列默认允许使用 [llama.cpp 的 `chat_template_kwargs.enable_thinking`](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)。需要兼容其他服务端时可设置 `MEW_WEB_DIRECT_RETRY=false` 关闭。其他地址和模型默认不发送这个选项。只有明确支持该参数的服务才适合显式设置 `true`，重答通过同一模型端点，可能计费。详见 [Qwen 的调用示例](https://huggingface.co/Qwen/Qwen3.5-4B)。

- 仅当已取得本轮证据，模型在思考阶段截断而没有可见正文时，服务才能丢弃草稿、关闭工具和思考并直接重答一次。修正引用沿用直接回答模式。工具参数不拼接，拒答、鉴权失败、传输失败、图片请求不触发此恢复。重答与修正均计入本轮的模型请求数。
- 配置的上限不超过 512 时，支持此选项的模型在强制搜索工具调用、已有证据且关闭工具的最终回答阶段可以直接生成。自由判断是否补查时仍可推理。此设置对编程助手和模型服务器的全局启动选项没有影响。
- 当没有可依据的回答或引用核对不通过时，前端应保留 `warnings` 和未核实提示。不能把 HTTP 200、收到一条来源或成功重答当成答案正确。

### 为常用页面补读正文

普通搜索无需维护网址清单。使用通用索引时，有些结果标题和网址正确，摘要却缺少所问的时间或版本。管理员可以选用 `MEW_WEB_READER_PAGES`，让 `deep` 模式在排序后补读常用的公开页面。没有命中的网址不会被请求，登记本身不增加排名。百科与 Tavily 优先用各自的段落接口。不要登记登录页、内网地址、含用户数据或操作副作用的页面。

在启动服务前设置环境变量，多个完整网址用英文逗号分隔。例如只登记两个公共文档页。

```powershell
$env:MEW_WEB_READER_PAGES = "https://docs.python.org/3/library/tomllib.html,https://science.nasa.gov/jupiter/jupiter-facts/"
```

1. 清单默认空，最多 512 项。要求小写 ASCII 域名、HTTPS、静态路径，不接受通配、附加端口、查询参数或片段。按搜索返回的规范化网址精确匹配，补读请求的完整地址只取自服务器配置。不能由模型、租户或仓库设置。限制服务对外的网络出口，管理员仍需检查所登记域名的所有权、解析地址和站点条款。参考 [OWASP 的 SSRF 防护建议](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html)。
2. 只选有摘要且进入最终结果的页面，每次检索至多两个主机，每个主机一页。独立发送 GET，校验证书，不沿用 Cookie、代理环境变量、模型密钥或搜索词，不跟随重定向。先读同站 `/robots.txt`，再按访问规则决定是否读正文。两次请求都计入总预算。404 和 410 视为没有规则。访问受限、服务器故障、限速要求或无法可靠识别的通配限制都可能导致保留原摘要。参考 [RFC 9309](https://www.rfc-editor.org/rfc/rfc9309.html)。
3. 只处理未压缩的 UTF-8 文本。规则文件上限 512 KiB，HTML 上限 2,000,000 字节，单个站点网络阶段上限 6 秒。提取静态正文，不执行脚本或加载资源。未命中查询内容或词面覆盖变差时保留原摘要。`reads` 中的 `id` 与来源编号一致，`calls` 统计该页用量，`status` 分别为 `passage` 已采用、`blocked` 访问规则限制、`error` 读取失败、`skipped` 没有合适片段。补读同一页面不增加独立信源数。正文依然是不可信的第三方材料。

### 核对实际网页

前三条命令每次发起 8 次实时检索，不调用模型。按完整目标网址验收，官网内其他页面和转载均不计。分别统计带摘录的页面、仅有标题的链接、上游不可用和 6 个事实词句。前两次不指定域名，`--deep` 允许提取正文。`--targeted` 同时限定目标域名并开启深度检索。若有页面缺少摘录，退出码为 1。`--require-facts` 还要求 6 个词句全部命中。不同时间的实网结果可能不同。

```powershell
.\.venv\Scripts\python.exe -m mewcode.web.check_pages --output open-pages.json
.\.venv\Scripts\python.exe -m mewcode.web.check_pages --deep --require-facts --output deep-pages.json
.\.venv\Scripts\python.exe -m mewcode.web.check_pages --targeted --output scoped-pages.json
```

下面的命令会实际调用模型和检索源，可能计费。它将检索检查换成 6 次临时问答。每题要求回答命中预期值、引用目标页面编号、该页摘录包含相应词句，并有本轮检索记录。可加 `--targeted` 限定官网。只保存计数、命中标记、错误状态与检索时间。退出码 0 要求全部满足。关键词检查可能漏掉同义改写，也可能误判同时包含错误说法的答案，不能替代逐条事实核实。

```powershell
.\.venv\Scripts\python.exe -m mewcode.web.check_pages --answers --output online-answers.json
```

需要区分检索没找到和回答漏引时，给上面的问答命令加 `--model-evidence` 并指定新的输出文件。它只在临时对话中调用 `POST /v1/chat?include_model_evidence=true`。响应额外返回 `model_evidence`，即本轮实际随模型请求发送且请求成功的检索摘录，可能包含最终没有引用的材料。请按不可信外部文本展示，不能把它们当成已经核对过的引用。普通会话带该参数返回 422，默认响应、流式接口和历史记录不增加这些摘录。

报告中 `input_known` 为有此回执的题数，`input_target` 为模型输入带有指定页面摘录的题数，`input_fact` 还要求这份摘录中出现预期词句。未回传时单题标为 `null`，无证据才记为否。客户端不保存原文、回答或查询。开启该选项时，退出码 0 还要求每题的模型输入均有目标事实。回执能说明服务在模型请求中提交了哪些材料，不能证明模型采纳了它们。

## 访问控制

`/v1/*` 全部使用 `Authorization: Bearer <用户访问令牌>`。启动时二选一，未配置身份或同时启用两种模式会拒绝启动。

- `MEW_WEB_CREDENTIALS` 是 JSON 数组。每个令牌为 32–256 位可打印、无空格的 ASCII 字符。给不同用户分配独立随机令牌，不在浏览器中保存整份配置。适合本地或受控试用。
- `MEW_WEB_JWT` 适合接入已有身份平台。使用管理员配置的 RSA 公钥校验 RS256 访问令牌。把签发方、服务专用受众、租户白名单和多个 `kid` 对应的公钥放在服务器。下面假定签发方已经发布了公钥文件。轮换时先并存新旧公钥并重启，待旧令牌过期后移除旧公钥。

```powershell
$env:MEW_WEB_CREDENTIALS = $null
$env:MEW_WEB_JWT = @{
  issuer="https://id.example.org/realms/team"
  audience="mew-api"
  public_keys=@{"key-1"=(Get-Content -Raw -LiteralPath ".\public.pem")}
  tenants=@("team-a","team-b")
  scope="mew:chat"
} | ConvertTo-Json -Depth 4 -Compress
```

令牌必须带有受信任的 `kid` 和 `typ`，载荷中包含 `iss`、`aud`、`exp`、`iat`、`sub`、`tenant_id` 和含指定权限的 `scope` 字符串。服务从签名后的 `tenant_id` 与 `sub` 获取身份，忽略请求中的租户或用户头。设置专用受众与作用域，身份平台须控制租户成员关系。这里提供资源服务器的验证能力，登录、发令牌、注销及吊销由接入方的身份平台负责。令牌验证参考 [PyJWT](https://pyjwt.readthedocs.io/en/stable/api.html) 和 [JWT 安全建议](https://www.rfc-editor.org/rfc/rfc8725.html)。

会话、请求幂等和偏好均由租户与用户联合隔离。越权会话与不存在的会话同样返回 404。同租户用户共享 `MEW_WEB_RPM` 每分钟请求限额和 `MEW_WEB_CONCURRENCY` 并发限额，默认 30 和 4。数据库短事务预占名额，完成或失败后释放，异常退出后最长 180 秒回收。跨域应用配置 `MEW_WEB_ORIGINS=https://chat.example.org,http://localhost:5173`，来源不带路径或尾斜杠，不接受通配符。默认不开放跨域。

## 对话和图片

```json
{
  "message": "请核实 FastAPI 是用什么语言开发的，并引用依据",
  "request_id": "31d70f14-e07d-4d18-b4fc-43b58e52837a",
  "search": "required",
  "search_options": {
    "topic": "code",
    "depth": "deep",
    "domains": ["github.com", "wikipedia.org"],
    "limit": 4
  }
}
```

`POST /v1/chat` 返回 `answer`、`citations`、`warnings`、`searched_at`、`search_calls`、`request_id` 和 `conversation_id`。按 `citations[].id` 映射正文中的 `[S1]`，用站点、标题和链接渲染来源卡片。摘要来自外界，展示文本需转义。将 `conversation_id` 带到下一轮以继续对话，使用新的 UUID 作为 `request_id`。同一用户对同一请求的成功重试复用结果，内容改变或同一会话正在生成返回 409。超过配额返回 429。模型错误或超时分别返回 502、504。

`images` 接受最多三张 `data:image/png;base64,...`、`data:image/jpeg;base64,...` 或 `data:image/webp;base64,...`。每张最多 1200 万像素，单张编码串最多 560 万字符、合计最多 840 万字符，请求体不超过 900 万字节。仅接受静态图片，解码核验实际格式，纠正方向、缩至 2048 像素内、去元数据并重编码。禁止传任意远程 URL。图片送给视觉模型，历史只留图片数、提问和文字回答。追问需要查看原图时应重新上传。

```powershell
$data = [Convert]::ToBase64String([IO.File]::ReadAllBytes((Resolve-Path ".\photo.png").Path))
$payload = @{message="图中有什么？";images=@("data:image/png;base64,$data");search="off";temporary=$true} | ConvertTo-Json
Invoke-RestMethod "$base/v1/chat" -Method Post -Headers $headers -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes($payload))
```

`temporary: true` 禁止连接历史，不读写偏好，不保存问答，也不持久缓存响应。临时请求仍受限额约束并会调用上游，不能保证上游不留存。普通对话读取最近 10 轮的有限文本，默认保留本地历史。删除偏好与删除会话相互独立。

偏好变更按租户和用户隔离。两个窗口同时提问，较早发起的回答如果后完成，不能覆盖用户之后明确修改或清除的字段。清空全部偏好也会阻止在途回答重新累积待确认的习惯。其他字段仍可学习，原回答可正常保存。先前请求已经交给模型的上下文不会因此撤回。

跨实例协调新增 `web_preference_guards` 表。只在偏好变更时有重叠请求才记录字段名与租约标识，随请求结束释放，异常退出后按原租约到期回收。不需要修改已有表。升级时先清空在途请求，使用有建表权限的账号启动单实例建表，再让全部服务实例使用新版本。

| 接口 | 用途 |
| --- | --- |
| `GET /v1/conversations` | 按最近更新时间列出会话 |
| `GET /v1/conversations/{id}` | 从最新记录起分页，页内按时间正序，列表与详情都支持 `offset`、`limit` |
| `DELETE /v1/conversations/{id}` | 删除本人的会话及其已保存回答 |
| `GET /v1/preferences`、`DELETE /v1/preferences` | 查看与清除本人的结构化偏好 |
| `PATCH /v1/preferences` | 仅更新指定场景的指定字段，值设为 `null` 可移除该项 |

前端可按 `GET /v1/capabilities` 的 `preference_choices` 构造选项。场景支持 `general`、`vision`、`search`、`review`、`test`。例如下方请求只让看图回答更简洁，撤销原来的格式要求。

```json
{"scope":"vision","changes":{"length":"简洁","format":null}}
```

`POST /v1/chat/stream` 接受同一请求体，返回 `text/event-stream`。浏览器通过 `fetch` 发送 POST 与令牌，按空行组装 SSE 帧后解析 `data:` 中的 JSON，忽略冒号开头的保活行。可能的 `stage` 包括 `model`、`search`、`evidence`、`citation_check`、`delta`、`done`、`error`。禁用搜索时支持 `delta.text` 增量。联网回答在校验完成前只给进度。收到 `done` 后用 `data.answer` 覆盖草稿，勿拼接两遍。若收到 `error`，读取事件内的 `status` 和 `detail`，丢弃草稿。反向代理应关闭缓冲并允许足够的超时时间。

## 搜索与证据

`POST /v1/search` 可独立使用，无需先发起对话。下例只向配置过的检索服务发送公开检索词。

```json
{
  "queries": ["FastAPI lifespan", "FastAPI 启动和关闭事件"],
  "topic": "code",
  "domains": ["fastapi.tiangolo.com", "github.com"],
  "depth": "deep",
  "limit": 6
}
```

| 变量 | 来源与用途 |
| --- | --- |
| `MEW_WEB_TAVILY_KEY` | [Tavily 高级检索](https://docs.tavily.com/documentation/api-reference/endpoint/search) 与[相关段落提取](https://docs.tavily.com/documentation/api-reference/endpoint/extract)，按上游计费 |
| `MEW_WEB_BRAVE_KEY` | [Brave Web Search](https://api-dashboard.search.brave.com/documentation/services/web-search) 与扩展摘要，新闻主题使用 [News Search](https://api-dashboard.search.brave.com/documentation/services/news-search) |
| `MEW_WEB_DEEPSEEK_SEARCH_KEY` | [DeepSeek Search](https://api-docs.deepseek.com/guides/search/)，单个查询按 128 字符截断 |
| `MEW_WEB_SEARXNG_URL` | 由管理员配置的 [SearXNG](https://docs.searxng.org/dev/search_api.html) 根地址，需开放 JSON 格式 |
| `MEW_WEB_PUBLIC_SEARCH=true` | 免密中英文百科与项目库。百科可用 [TextExtracts](https://www.mediawiki.org/wiki/Extension%3ATextExtracts) 取导语与正文，GitHub 用于代码或项目查询。这两项覆盖有限，不能代替通用网页索引 |

自建聚合搜索在 `deep` 模式下会对首轮漏掉的指定域名做至多三次补查。只向配置的 SearXNG 发送显式查询词和已验证的 `site:` 限制，仍在本地核对域名。上游可能忽略该语法，详见 [SearXNG 搜索接口](https://docs.searxng.org/dev/search_api.html)。只返回标题、缺少摘要时，按指定域名保留最多三条相关入口到 `links`，不分配证据编号，不计入事实覆盖，也不可用来验证答案。要求日期范围时不会返回这种链接。所有上游不可用时明确提示检索故障，禁止把故障推断成事实不存在。

默认不启用外部搜索。聊天可选 `auto`、`required`、`off`。时效性、明确查证等会要求检索，常规写作、普通看图、明确禁止联网或检测到敏感信号时限制外查。其余问题可由支持工具的模型选择检索。查询过滤无法识别所有秘密，不应提交个人凭证。显式的 `search_options` 优先于模型参数。

一次工具请求支持 1–3 个互补查询，主题 `general`、`news`、`code`，可限制最多 8 个公开域名和日期范围 `day`、`week`、`month`、`year`，每轮 1–10 条。域名按完整域名和子域匹配。过滤明确过期的结果，缺日期的资料带警告，不能据此推断发布日期。`snippets` 使用摘要，`deep` 在预算内补取已命中网页的相关段落。后端不跟随模型给出的链接。可选的页面补读只使用[服务端登记的完整地址](#为常用页面补读正文)。不同引擎并发请求、去除跟踪参数、合并多源排名和重复片段，兼顾子问题覆盖与站点多样性。聊天最多两轮检索，每次对话请求合计最多 12 次检索及提取请求，单批并发上限 4。当模型还可调用工具时，深度搜索首轮最多使用八次请求，给后续追查至少留四次。预算不足以执行所有组合时，优先覆盖不同子问题，并均衡分配引擎。摘要模式、没有工具能力或单独调用搜索接口时无需预留下一轮。百科和项目库会跳过不符合用户域名限制的专用源。单一来源失败可返回部分结果。免密和自建源发生临时连接故障或返回 502–504 时，若有剩余预算可重试一次。若此次只使用 GitHub 或百科其中一个专用索引，首次超时也可用剩余预算重试一次，额外网络等待上限 3 秒。不会重放付费搜索请求或自动重试 429。

工具反馈的 `attempts` 显示各引擎的检索词摘要、状态和命中数。聚合源未响应的上游数量在 `unavailable` 中，有结果但覆盖不全时为 `partial`，没有结果且有上游故障时标为 `error`。`sources` 保留编号、摘录、域名、URL、来源引擎、查询编号、可用的发布日期和 `snippet/passage` 类型。当不同站点在相同表述里给出不同数值时，`disagreements` 标记可能存在的口径差异和各自来源。`uncovered`、`warnings` 与 `guidance` 帮助模型判断是否补查。针对中英文单项目开发语言问题，首次查询已包含该项目时会优先检索精确名称。GitHub 摘录须对应同名仓库，且主要语言与结论一致。其他材料检查标题或摘录中的实现关系。这个规则可能遗漏别名和同名项目，需要查看具体仓库归属。回答检查本轮引用编号、常见技术实体、日期、时刻、部分带单位的数字、百分比及版本号。常见事件与年份在同一短分句中能一一对应时，还会检查是否混淆始建、完工、发布或生效时间。单句只有一个相关时间或版本时，会区分停止入馆和闭馆、文档版本和功能引入版本。失败后给模型一次纠正机会，仍失败则返回证据不足的说明。校验无法确认每句的语义蕴含、来源独立性或事实真伪，重要结论应点开原始资料复核。

深度检索中，首轮同等过滤条件下的多个查询会尽量合并。`guidance` 按子问题返回最多三个词面匹配的候选编号，区分完全没有结果与相关词过少。候选只能指向实际返回的来源。若用户问题或工具结果只提供了第一步线索，模型可以在剩余预算内用已见的公开名称或日期继续查询。明确要求检索时，第一步要求兼容的模型使用工具。若上游明确拒绝强制选择参数，或首轮强制选择工具时只生成被截断的调用，后端会丢弃残缺参数，可从简单的公开问题中提取检索词。图片、私人内容和后续指令不会自动拼入这个降级查询。

百科深度检索会从已校验的检索词中提取完整名称，预算允许时最多补查两个未命中标题，保留接口返回的简繁标题映射。只认已支持的英文或中文百科主机。先批量取同语言导语。查询涉及词条名之外的细节且导语覆盖不足时，在同一轮剩余额度中最多再串行读取两个相关词条。按子问题分配机会，优先完整的长名称。只向原语种百科 API 发送词条名。在本地对正文前 24 万字符按重叠窗口排序，保留导语和最多两段相关内容，总计不超过 1,600 字符。正文覆盖的查询词比原摘要少时保留原摘要，来源类型仍标记为 `snippet`。相关性依据词面估算，不能保证段落含有答案。

## 验证实际接入的服务

不依赖公网的连续追问、交叉引用和租户隔离评测见[多轮网页检索](long-horizon-evaluation.md#多轮网页检索)。

使用独立的测试账号。检查只发送内置公开问题和程序生成的图片，问答均为临时请求。搜索和模型调用仍可能计费。默认只检查健康、能力和一次检索。`--sites` 追加 8 条中英文检索，检查预设官网在不限制域名时的排名。`--passages` 追加 8 道中英文百科词条检索，逐题检查预设地址、标题与事实词句，要求全部命中。`--questions` 追加 3 道公开题，`--vision` 追加 1 次蓝色图片识别。`--charts` 追加 3 个临时请求，分别检查条件计数、柱状图读数和双图增量比较。各选项均可单独使用。

```powershell
$env:MEW_WEB_USER_TOKEN = $token
.\.venv\Scripts\python.exe -m mewcode.web.verify --base $base
.\.venv\Scripts\python.exe -m mewcode.web.verify --base $base --sites
.\.venv\Scripts\python.exe -m mewcode.web.verify --base $base --passages
.\.venv\Scripts\python.exe -m mewcode.web.verify --base $base --questions --vision --charts
```

退出码 0 表示所选样本满足预设条件。`--sites` 需要通用搜索源，要求每个预设域名均排在前三，同时报告首位命中和前六条内的平均倒数排名。公开问答题要求答案和正文实际引用的同一条证据都包含预期信息。未配置模型、检索无结果或模型拒答时按未通过处理。详细结果和限制见[验收记录](assistant-validation.md)。


### 独立站点和三问组合

如需区分通用索引与百科混合时的排名变化，在自己的服务上配置 `MEW_WEB_SEARXNG_URL`。分别关闭和开启 `MEW_WEB_PUBLIC_SEARCH`，重启后写入不同的输出文件。每集请求 `/v1/search` 16 次，共有 24 个检索词实例。上游可能计费。使用已有归档的 `--regrade` 不访问网络。

```powershell
$env:MEW_WEB_USER_TOKEN = $token
.\.venv\Scripts\python.exe -m mewcode.evaluation.horizon.sites --base $base --split dev --output dev-sites.json
.\.venv\Scripts\python.exe -m mewcode.evaluation.horizon.sites --base $base --split holdout --output held-sites.json
.\.venv\Scripts\python.exe -m mewcode.evaluation.horizon.sites --regrade held-sites.json
```

调用方只发送查询和条数。归档记录返回域名与子问题的关系，不含正文、完整网址或凭证。线上两次检索可能收到不同候选，直接运行不构成同输入对照。查看[同一批响应的排名对照](long-horizon-results.md#目标站点与跨主题检索)时，单问和三问分别计分，组合的完整组要求三个目标同时出现。

普通问题如果在聚合索引和百科命中同一个百科页面，只累加通用索引的权重。明确检索维基百科时保留专用源的信号。多问先选覆盖新问题的结果，条数足够时为各问题再选一条供交叉核对。没有证据的子问题仍会出现在 `uncovered` 中。
