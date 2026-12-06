# 停掉后台运行的 Saymore（含主界面子进程）。
$here = Split-Path -Parent $MyInvocation.MyCommand.Definition
$procs = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.CommandLine -like "*saymore.main*" -or $_.CommandLine -like "*voice_input.py*" -or $_.CommandLine -like "*run_saymore.py*" -or $_.CommandLine -like "*saymore.ui.main_window*" }
$procs | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; Write-Host "已停 PID $($_.ProcessId)" }
# 硬杀 python 会跳过 atexit,llama-server 子进程不会自己死 → 必须显式收掉,否则孤儿占显存(端口写死单实例,按镜像名杀不误伤)
Get-Process llama-server -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.Id -Force; Write-Host "已停 llama-server PID $($_.Id)" }
# 强杀主界面不会再走 clear_pid，清掉遗留记录，下次 is_open 按新进程重新判断
Remove-Item (Join-Path $here ".ui_main.pid") -Force -ErrorAction SilentlyContinue
if (-not $procs) { Write-Host "python 侧没在运行(llama-server 已顺带清理)。" }
