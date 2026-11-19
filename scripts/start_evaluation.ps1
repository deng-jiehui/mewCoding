param(
    [int]$Port = 8765,
    [string]$DataRoot = "",
    [string[]]$ImportPaths = @()
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$pythonPath = Join-Path $projectRoot ".venv/Scripts/python.exe"
if (-not (Test-Path -LiteralPath $pythonPath)) {
    $pythonPath = "python"
}
if (-not $DataRoot) {
    $DataRoot = Join-Path $projectRoot ".mewcode/evaluation"
}
$arguments = @("-m", "mewcode.evaluation.web", "--root", $DataRoot, "--port", "$Port")
foreach ($path in $ImportPaths) {
    $arguments += @("--import", $path)
}
Push-Location $projectRoot
try {
    & $pythonPath @arguments
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
