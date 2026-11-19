param([switch]$UseMirror)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$serviceRoot = Join-Path $projectRoot ".mewcode/services/opik"
$sourceRoot = Join-Path $serviceRoot "source"
$version = "2.2.143-7434"
New-Item -ItemType Directory -Force -Path $serviceRoot | Out-Null
if (-not (Test-Path -LiteralPath (Join-Path $sourceRoot ".git"))) {
    git clone --depth 1 --branch $version --filter=blob:none --sparse https://github.com/comet-ml/opik.git $sourceRoot
    if ($LASTEXITCODE -ne 0) { throw "Opik 源码下载失败" }
    git -C $sourceRoot sparse-checkout set deployment/docker-compose
    if ($LASTEXITCODE -ne 0) { throw "Opik 部署文件准备失败" }
}
$sourceRevision = git -C $sourceRoot rev-parse HEAD
if ($sourceRevision -ne "ad8002cbe4bd5892582bbf88307f1e5f5a0adda8") {
    throw "现有 Opik 源码版本不符，请核对后切换到 $version；脚本不会覆盖已有修改"
}
$environmentPath = Join-Path $serviceRoot "deployment.env"
@"
OPIK_VERSION=$version
CREATE_DEMO_DATA=false
NGINX_PORT=5173
"@ | Set-Content -LiteralPath $environmentPath -Encoding utf8
$overridePath = Join-Path $serviceRoot "local.yaml"
$overlay = @"
services:
  frontend:
    ports: !override
      - "127.0.0.1:5173:5173"
"@
if ($UseMirror) {
    $overlay += @"

  mysql:
    image: docker.m.daocloud.io/library/mysql:8.4.2
  redis:
    image: docker.m.daocloud.io/library/redis:7.2.4-alpine3.19
  zookeeper:
    image: docker.m.daocloud.io/library/zookeeper:3.9.4
  clickhouse-init:
    image: docker.m.daocloud.io/library/alpine:latest
  clickhouse:
    image: docker.m.daocloud.io/clickhouse/clickhouse-server:26.3.62.3-alpine
  minio-init:
    image: docker.1ms.run/cloudpirates/image-minio:RELEASE.2025-10-15T17-29-55Z-hardened
  minio:
    image: docker.1ms.run/cloudpirates/image-minio:RELEASE.2025-10-15T17-29-55Z-hardened
  mc:
    image: docker.1ms.run/cloudpirates/image-minio:RELEASE.2025-10-15T17-29-55Z-hardened
"@
}
$overlay | Set-Content -LiteralPath $overridePath -Encoding utf8
$composePath = Join-Path $sourceRoot "deployment/docker-compose/docker-compose.yaml"
docker compose --env-file $environmentPath -p mewcode-opik -f $composePath -f $overridePath --profile opik up -d --no-build --pull missing
if ($LASTEXITCODE -ne 0) { throw "Opik 启动失败，请查看本项目容器日志" }
Write-Host "Opik 已启动：http://127.0.0.1:5173；评测控制台单独运行 start_evaluation.ps1"
