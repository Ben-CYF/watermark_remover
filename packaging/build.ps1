# 一键打包脚本：PyInstaller → 复制 FFmpeg → Inno Setup 安装包
# 用法（在项目根目录）：
#   powershell -ExecutionPolicy Bypass -File packaging\build.ps1
# 可选环境变量：
#   WM_FFMPEG_SOURCE  FFmpeg 的 bin 目录（默认 D:\ffmpeg\bin）

$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root

$ffSrc = $env:WM_FFMPEG_SOURCE
if (-not $ffSrc) { $ffSrc = "D:\ffmpeg\bin" }
if (-not (Test-Path (Join-Path $ffSrc "ffmpeg.exe"))) {
    throw "未找到 ffmpeg.exe，请设置 WM_FFMPEG_SOURCE 指向 FFmpeg 的 bin 目录"
}

Write-Host "==> 1/4 PyInstaller 打包"
python -m PyInstaller --noconfirm --clean --distpath dist --workpath build packaging\app.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 打包失败" }

$appDir = Join-Path $root "dist\WatermarkRemover"
$ffDst = Join-Path $appDir "ffmpeg"
New-Item -ItemType Directory -Force -Path (Join-Path $ffDst "bin") | Out-Null

Write-Host "==> 2/4 集成 FFmpeg / FFprobe"
Copy-Item (Join-Path $ffSrc "ffmpeg.exe") (Join-Path $ffDst "bin") -Force
Copy-Item (Join-Path $ffSrc "ffprobe.exe") (Join-Path $ffDst "bin") -Force
$ffRoot = Split-Path $ffSrc -Parent
foreach ($name in @("LICENSE", "README.txt")) {
    $p = Join-Path $ffRoot $name
    if (Test-Path $p) { Copy-Item $p $ffDst -Force }
}
Copy-Item (Join-Path $root "README.md") $appDir -Force
Copy-Item (Join-Path $root "packaging\安装说明.txt") $appDir -Force

Write-Host "==> 3/4 自检内置 FFmpeg"
$report = Join-Path $env:TEMP "wm_frozen_selftest.txt"
& (Join-Path $appDir "WatermarkRemover.exe") "--selftest" $report
if ($LASTEXITCODE -ne 0) {
    Get-Content $report -ErrorAction SilentlyContinue
    throw "打包后自检失败"
}
Get-Content $report

Write-Host "==> 4/4 Inno Setup 生成安装包"
$iscc = Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"
if (-not (Test-Path $iscc)) {
    $iscc = Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe"
}
if (-not (Test-Path $iscc)) { throw "未找到 Inno Setup 的 ISCC.exe" }
& $iscc "packaging\installer.iss"
if ($LASTEXITCODE -ne 0) { throw "Inno Setup 打包失败" }

Write-Host ""
Write-Host "完成：release\WatermarkRemover-Setup-1.0.0.exe"
