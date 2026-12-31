param(
    [string]$Version = "0.71.4",
    [switch]$SkipInstaller
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $Root

$py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $py)) {
    throw "找不到项目虚拟环境 Python：$py"
}

& $py -m PyInstaller --noconfirm --clean "packaging\DSLB.spec"
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller 打包失败（exit $LASTEXITCODE）"
}

$distDir = Join-Path $Root "dist\DSLB"
if (-not (Test-Path -LiteralPath (Join-Path $distDir "DSLB.exe"))) {
    throw "未找到打包产物 dist\DSLB\DSLB.exe"
}
Copy-Item -LiteralPath (Join-Path $Root "packaging\TESTER_README.txt") -Destination (Join-Path $distDir "使用说明.txt") -Force

if (-not $SkipInstaller) {
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
        (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
        (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe")
    )
    $iscc = $candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    if (-not $iscc) {
        throw "未找到 Inno Setup 6 的 ISCC.exe，请先安装 Inno Setup 6"
    }
    New-Item -ItemType Directory -Path (Join-Path $Root "dist\installer") -Force | Out-Null
    & $iscc "/DMyAppVersion=$Version" (Join-Path $Root "packaging\DSLB.iss")
    if ($LASTEXITCODE -ne 0) {
        throw "Inno Setup 编译失败（exit $LASTEXITCODE）"
    }
}

$portableZip = Join-Path $Root "dist\DSLB-$Version-portable.zip"
if (Test-Path -LiteralPath $portableZip) {
    Remove-Item -LiteralPath $portableZip -Force
}
& tar.exe -a -c -f $portableZip -C (Join-Path $Root "dist") "DSLB"
if ($LASTEXITCODE -ne 0) {
    throw "便携版 ZIP 压缩失败（exit $LASTEXITCODE）"
}

Write-Output "BUILD OK"
Write-Output "portable: $distDir"
Write-Output "zip: $portableZip"
if (-not $SkipInstaller) {
    Write-Output "installer: $(Join-Path $Root "dist\installer\DSLB-Setup-$Version.exe")"
}
