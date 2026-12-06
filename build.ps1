# -*- coding: utf-8 -*-
# 打包 Saymore 绿色版（onedir，免安装）。
#
# 用法：
#   .\build.ps1                    # 用 .venv-build 打包，产出 dist\Saymore + dist\Saymore-Portable-<版本>.zip
#   .\build.ps1 -UseDevVenv        # 直接用现有 .venv（依赖已装好，省一次建环境）
#   .\build.ps1 -IncludeModels     # 把 models\ 一起打进去（完整离线版，约 +1.5 GB）
#   .\build.ps1 -NoZip             # 只生成 dist\Saymore 目录，不压缩
#   .\build.ps1 -RebuildVenv       # 强制重建 .venv-build
#
# 产物：
#   dist\Saymore\Saymore.exe                 ← 双击即用，无需安装
#   dist\Saymore-Portable-<版本>.zip         ← 发给用户的绿色压缩包
param(
    [switch]$UseDevVenv,
    [switch]$IncludeModels,
    [switch]$NoZip,
    [switch]$RebuildVenv,
    [string]$Version = ""
)

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
Set-Location $root
$env:PYTHONUTF8 = "1"

# ---- 版本号：从 saymore/version.py 读，-Version 可临时覆盖 ----
if (-not $Version) {
    $line = Select-String -Path (Join-Path $root "saymore\version.py") `
        -Pattern '__version__\s*=\s*"([^"]+)"' | Select-Object -First 1
    if (-not $line) { throw "读不到 saymore/version.py 里的 __version__" }
    $Version = $line.Matches[0].Groups[1].Value
}
Write-Host "== Saymore Portable $Version =="

# ---- 选择 Python 环境 ----
if ($UseDevVenv) {
    $venv = Join-Path $root ".venv"
    if (-not (Test-Path (Join-Path $venv "Scripts\python.exe"))) {
        throw "找不到 .venv，先按 README 建好开发环境，或去掉 -UseDevVenv"
    }
} else {
    $venv = Join-Path $root ".venv-build"
    if ($RebuildVenv -and (Test-Path $venv)) {
        Write-Host "== 重建 .venv-build =="
        Remove-Item -Recurse -Force $venv
    }
    $venvPy = Join-Path $venv "Scripts\python.exe"
    if (-not (Test-Path $venvPy)) {
        Write-Host "== 创建 .venv-build =="
        python -m venv $venv
        if ($LASTEXITCODE -ne 0) { throw "创建 .venv-build 失败" }
    }
    Write-Host "== 安装/更新运行时依赖 =="
    & $venvPy -m pip install --upgrade pip
    & $venvPy -m pip install -r (Join-Path $root "requirements-runtime.txt")
    if ($LASTEXITCODE -ne 0) { throw "pip install 失败" }
}
$py = Join-Path $venv "Scripts\python.exe"

# 确认 PyInstaller 可用（-UseDevVenv 时可能还没装）
& $py -c "import PyInstaller" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "== 安装 PyInstaller =="
    & $py -m pip install "pyinstaller>=6.0"
    if ($LASTEXITCODE -ne 0) { throw "安装 PyInstaller 失败" }
}

# ---- 清理旧产物并跑 PyInstaller ----
Write-Host "== 清理 build\dist =="
Remove-Item -Recurse -Force (Join-Path $root "build"), (Join-Path $root "dist") -ErrorAction SilentlyContinue

Write-Host "== PyInstaller =="
& $py -m PyInstaller (Join-Path $root "saymore.spec") --clean --noconfirm `
    --distpath (Join-Path $root "dist") --workpath (Join-Path $root "build")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 失败" }

$distDir = Join-Path $root "dist\Saymore"
$exe = Join-Path $distDir "Saymore.exe"
if (-not (Test-Path $exe)) { throw "找不到 $exe" }

# ---- 把用户可见资源摆到 exe 同级目录（见 saymore/paths.py） ----
Write-Host "== 复制运行资源 =="
foreach ($name in @("terms.txt", "silero_vad.onnx", "saymore.ico")) {
    $src = Join-Path $root $name
    if (-not (Test-Path $src)) { throw "缺少运行资源：$name" }
    Copy-Item $src $distDir -Force
}

Copy-Item (Join-Path $root "polish_lora") $distDir -Recurse -Force
Copy-Item (Join-Path $root "llama-cpp") $distDir -Recurse -Force
Get-ChildItem (Join-Path $distDir "polish_lora") -Filter "*.bak" -Recurse -ErrorAction SilentlyContinue |
    Remove-Item -Force

if ($IncludeModels) {
    if (-not (Test-Path (Join-Path $root "models"))) { throw "找不到 models\，无法打完整离线版" }
    Write-Host "== 内置 ASR 模型（约 1.5 GB） =="
    Copy-Item (Join-Path $root "models") $distDir -Recurse -Force
}

# 兜底清掉可能混入的开发态文件；绿色版首启由程序自己生成干净 config
$devFiles = @(
    "config.json", "logs", ".webview2", "typed_history", "typed_history.jsonl",
    "typed_history.jsonl.bak", "hotwords.json", "hotwords.txt",
    ".launch_count", ".ready", ".ui_main.pid", ".open_main_after_restart",
    ".tray_notice", ".tray_notice_seen", ".update_status.json", ".update_control.json",
    ".download_status.json", ".download_control.json", "reminders.json",
    "reminders", "comtypes_cache"
)
foreach ($name in $devFiles) {
    $p = Join-Path $distDir $name
    if (Test-Path $p) { Remove-Item -Recurse -Force $p }
}

# ---- 绿色版使用说明 ----
$readmeText = @"
Saymore 绿色版 v$Version
====================

1. 解压到任意可写目录（不要放 C:\Program Files 等需要管理员权限的位置）。
2. 双击 Saymore.exe 启动。首次启动会自动下载语音模型（约 1.5 GB，
   存到 models\Qwen3-ASR-1.7B-GGUF\），下载完成后程序自动重启。
3. 系统托盘出现小猫图标后即可按住 Caps Lock 说话（可在设置里换键）。
4. 退出：托盘图标右键 →「退出程序」。
5. 卸载：直接删除整个文件夹。配置 config.json、术语 terms.txt 会随文件夹删除；
   历史热词保存在 %APPDATA%\Saymore，需要时手动删除。
6. 本版本免安装，不会写入控制面板卸载项；开机自启需在设置里手动勾选。

Windows 10/11 x64；建议放在有写入权限的 D 盘目录。
"@
$utf8Bom = [System.Text.UTF8Encoding]::new($true)
[System.IO.File]::WriteAllText((Join-Path $distDir "使用说明.txt"), $readmeText, $utf8Bom)

# ---- 统计 ----
$size = (Get-ChildItem $distDir -Recurse -File | Measure-Object Length -Sum).Sum
Write-Host ("== 绿色版目录：{0}  ({1:N0} MB) ==" -f $distDir, ($size / 1MB))

if ($NoZip) {
    Write-Host "已跳过压缩。可直接运行：$exe"
    exit 0
}

# ---- 压缩：优先 7-Zip，其次 Windows 自带 tar（bsdtar 支持 zip） ----
$zip = Join-Path $root "dist\Saymore-Portable-$Version.zip"
if (Test-Path $zip) { Remove-Item $zip -Force }

$sevenZip = $null
foreach ($c in @(
    "7z",
    "C:\Program Files\7-Zip\7z.exe",
    "C:\Program Files (x86)\7-Zip\7z.exe",
    "D:\Program Files\7-Zip\7z.exe"
)) {
    $cmd = Get-Command $c -ErrorAction SilentlyContinue
    if ($cmd) { $sevenZip = $cmd.Source; break }
    if (Test-Path $c) { $sevenZip = $c; break }
}

Write-Host "== 压缩 =="
if ($sevenZip) {
    Write-Host "使用 7-Zip：$sevenZip"
    Push-Location (Join-Path $root "dist")
    try {
        # -mcu=on：强制 UTF-8 文件名并置 0x800 标志，否则中文「使用说明.txt」在资源管理器里是乱码
        & $sevenZip a -tzip -mx=5 -mcu=on -y $zip "Saymore" | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "7-Zip 压缩失败" }
    } finally { Pop-Location }
} else {
    $tar = Get-Command tar.exe -ErrorAction SilentlyContinue
    if (-not $tar) { throw "找不到 7-Zip 或 tar.exe，无法生成 zip；可加 -NoZip 只保留目录" }
    Write-Host "使用 tar：$($tar.Source)"
    & $tar.Source -a -c -f $zip -C (Join-Path $root "dist") "Saymore"
    if ($LASTEXITCODE -ne 0) { throw "tar 压缩失败" }
}

$zipSize = (Get-Item $zip).Length
$hash = (Get-FileHash $zip -Algorithm SHA256).Hash
$shaFile = [System.IO.Path]::ChangeExtension($zip, ".sha256.txt")
"$hash  $(Split-Path $zip -Leaf)" | Set-Content -Path $shaFile -Encoding ascii

Write-Host ("== 完成：{0}  ({1:N0} MB) ==" -f $zip, ($zipSize / 1MB))
Write-Host "SHA-256: $hash"
Write-Host "校验文件：$shaFile"
