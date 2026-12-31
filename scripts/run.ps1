$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
    Write-Error "找不到虚拟环境：$python（先按 README 创建 .venv 并 pip install -e .）"
}
& $python -m dslb @args
exit $LASTEXITCODE
