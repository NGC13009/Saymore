# 一键后台启动 Saymore。用 venv 里的 pythonw.exe（无黑窗、无控制台），
# 日志按日切分落到 logs\voice_input-YYYY-MM-DD.log（utf-8，每行带毫秒时间戳）。已在跑就不重复启。
# 用法：powershell -ExecutionPolicy Bypass -File start.ps1

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Definition
$pythonw = Join-Path $here ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $pythonw)) { throw "找不到 $pythonw，先按 README 建 .venv 并装依赖" }

$running = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -like "*saymore.main*" -or $_.CommandLine -like "*voice_input.py*" }
if ($running) { Write-Host "已在运行（PID $($running.ProcessId -join ',')），跳过启动。"; return }

# 上次退出可能留下主界面子进程：它不随后端退出，用户重开时会误以为"start 又自动弹设置"。
# 后端没在跑就说明这是遗留窗口，起新后端前先收掉。
$ui = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.CommandLine -like "*saymore.ui.main_window*" }
$ui | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; Write-Host "已关闭遗留主界面 PID $($_.ProcessId)" }
if ($ui) { Remove-Item (Join-Path $here ".ui_main.pid") -Force -ErrorAction SilentlyContinue }

Start-Process $pythonw -ArgumentList "-m","saymore.main" -WorkingDirectory $here
Write-Host "已后台启动。日志目录：logs\ 。停用：powershell -File stop.ps1"
