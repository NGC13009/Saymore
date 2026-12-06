# 开发环境记录

## 环境

- Windows + PowerShell 7，Python 3.12.10。
- 虚拟环境：`.venv`（`python -m venv .venv`）。
- 安装依赖：`.\.venv\Scripts\python.exe -m pip install -r requirements.txt`。
- 跑单元测试：`.\.venv\Scripts\python.exe -m unittest discover -s tests -v`。
- 启动 / 停止后台：`powershell -ExecutionPolicy Bypass -File start.ps1` / `stop.ps1`。
- 日志：`logs\voice_input-YYYY-MM-DD.log`、`logs\boot.log`。

## 运行资源不在源码仓库里

`.gitignore` 忽略了以下运行必需项，从 GitHub 直接 clone 的源码目录不会自带：

```text
models\Qwen3-ASR-1.7B-GGUF\   # ASR 主模型 + mmproj
llama-cpp\                     # llama.cpp 预编译 Vulkan 版
silero_vad.onnx                # Silero VAD
```

从官方 Release 安装包取与源码版本一致的资源：把 `Saymore-Setup-x.y.z.exe` 静默安装到临时目录，跳过快捷方式和自启任务，然后复制上述目录；装包自带的 `Saymore.exe` 不必使用。示例：

```powershell
Start-Process $setup -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/SP-','/NOICONS','/TASKS=""',"/DIR=$tmp") -Wait
```

注意：安装包的 `[Run]` 在静默模式下会拉起一次 `Saymore.exe`，它会自动创建 `config.json` 并开始下载模型；取完资源后要结束该进程，再用 `unins000.exe /VERYSILENT` 卸载临时安装。

主 ASR 模型也可直接从 ModelScope 下载（支持断点续传）：

```text
https://modelscope.cn/api/v1/models/frankzch/Qwen3-ASR-1.7B-GGUF/repo?Revision=master&FilePath=Qwen3-ASR-1.7B-IQ4_NL.gguf
```

## 指令词（用户自定义语音命令）

- `send_words` / `confirm_words` / `undo_words` / `clear_words` / `polish_words` / `quit_words` / `reminder_to_dictation_words` 默认全部为空，设置界面允许删到一个不剩。不要再加「每类至少保留一个词」的校验，也不要像以前那样把「整理」强塞回 `polish_words`。空集合在任何命令分支里都天然不匹配，无需额外兜底。

## 依赖注意

- 录音方式已改为按住说话：`saymore/win/ptt.py` 轮询按键状态，不注册系统热键、不吞键；麦克风只在按住超过 `ptt_hold_seconds` 后由 `Recorder.start()` 打开，松开即 `Recorder.stop()`。默认 `ptt_key=caps lock`，用 `GetAsyncKeyState(VK_CAPITAL)` 查物理键；`right alt` 同时查 AltGr 和右 Alt 两种上报方式，其它键走 `keyboard.is_pressed`。
- Caps Lock 是切换键：只有长按越过阈值、真正开始录音后才标记 `_caps_dirty`，松开/退出时用 `keybd_event(VK_CAPITAL)` 补按一次还原；不足阈值的短按不还，保留正常大写切换。不要改成短按也还原，否则 Caps Lock 无法正常当大写键用。
- 阈值语义是“达到阈值才开始录音”，所以按住后的前 `ptt_hold_seconds` 不会进音频。若以后要避免吞掉首字，需要设计预录缓冲，而不是简单把开麦提前（那会让短按也访问麦克风）。
- 自动发送：`stop_recording()` 在 `recorder.stop()` 之后往 `seg_queue` 投 `utterance_end`；worker 按 FIFO 转写完本轮所有分段后调用 `auto_send_after_utterance()`。用 `state["text_serial"]`（每入面板一句 +1）与 `state["auto_send_serial"]` 判断本轮是否有新文字，避免空按、清空、发送失败后重复发旧缓存。顺序不能反：必须先 `recorder.stop()` 再投结束标记。该函数受 `auto_send` 配置（默认 True）门控：关掉说明只把识别文字攒进面板，等发送指令词/标题栏按钮手动触发；`utterance_end` 分支里的 `status`/`last_activity` 收尾要在函数外照常跑。
- 整理开关有两层：`local_polish` 控制本地整理模型是否加载（手动整理也依赖它）；`auto_polish` 只控制自动发送前是否整理，两者独立。`TextBuffer.flush_all(polish=...)` / `_commit(..., polish=...)` 负责跳过整理直接提交原文。
- 悬浮猫默认隐藏：`overlay_should_show(state, now, editing)` 是唯一可见性判定（纯函数，单测在 `tests/test_overlay_visibility.py`）；`overlay_always_visible` 控制常驻，其余条件包括录音/识别/整理/发送、未发送缓存、warn、编辑、nod、warming、运行环境未就绪、主界面开着。`render()` 隐藏时直接 return，只保留 120ms 定时器轮询，别再把它改回常驻绘制。主界面是否开着由 `tray_notice_watcher` 每 0.3s 调 `saymore.win.ui_window.is_open(CONFIG_PATH)` 写入 `state["main_open"]`。
- 悬浮窗露脸延迟：`start_recording()` 把 `state["overlay_show_at"]` 设为 `now + overlay_delay_seconds`（默认 0.3s），`overlay_should_show()` 只门控 recording/speaking/transcribing 这组语音输入状态，未到时刻就继续隐藏；缓存文字、warn、常驻、warming 等其它理由不受影响。目的：`state["recording"]=True` 早于 `recorder.start()` 真正开流，窗口若立刻弹出，用户照提示抢先开口会漏掉首字。延迟从开始录音算起，且短句在延迟内进入识别阶段也继续等，避免闪一下再弹。改这个逻辑别把门控套到非语音状态上，否则发送失败缓存/告警会被藏起来。
- 主界面跨进程定位一律走 `saymore/win/ui_window.py`（`.ui_main.pid` + 按 pid 枚举可见顶层窗口），**禁止再用窗口标题判断**：VS Code 打开 Saymore 目录时窗口标题就是 `Saymore`，按标题会把编辑器误认成主界面并把焦点/重启关闭操作打到它身上。UI 进程拿到互斥量后立刻登记 pid（预热窗口也要能被找到）；`webview.start()` 的 finally 里清理；重启前 `_close_main_window()` 也按 pid 结束进程。`is_open()` 只认可见窗口——常驻隐藏窗口不算“打开”，悬浮猫照常隐藏。
- `saymore/ui/style.py` 的右键菜单/确认框优先用 tkinter 自绘；基础 Python 没编 tkinter 时（本机 `C:\Program Files\Python312` 就是）自动退回原生 `TrackPopupMenu`/`MessageBoxW`。原生菜单用一个屏幕外可见工具窗口当 owner，并临时 `AttachThreadInput` 拿前台权限，否则菜单会闪一下就消失。
- 模型预加载：`LlamaASR` 构造完成后立即调 `warm_model_async()`，不等第一次录音；它用 `_warm_lock` + `state["warming"]` 去重，启动加载失败时首次录音会再调一次重试。`LlamaASR.start()` 自身有 `_start_lock` 双检，启动线程和转写线程并发调用不会双开 llama-server。
- `config.json` 是本地生成、不入库；首次启动时 `device=auto` 会探测 Vulkan 和独显显存，本机探测结果为 `cuda`。`config_version` 用于一次性迁移旧默认值：版本 <2 且 `ptt_key` 仍是旧默认 `right alt` 时改为 `caps lock`；版本 <3 且 `auto_enter` 仍是旧默认 `True` 时改为 `False`（早期版本默认每句后按回车，会多出换行）。用户在当前版本显式设置的值不动。
- 运行环境自检：`saymore.runtime_check.check(cfg)` 返回 `ready/missing/present`，主界面「运行环境」tab 也用它。
- 程序已完全移除 TTS/语音提示（`saymore/tts.py` 已删除，`edge-tts` 依赖也已移除）；提醒模式的回复改走 `ReminderMode.on_say` 回调，由主程序显示在悬浮面板。
- Windows 下任何 `subprocess` 启动控制台程序（ffmpeg、llama-server、taskkill 等）都必须带 `creationflags=CREATE_NO_WINDOW`（或 `DETACHED_PROCESS`）。`pythonw` 父进程没有控制台，漏了标志会每调用一次闪一个黑色终端窗口。
- 主界面冷启动：子进程顶层绝对不要导入 `saymore.audio.mic_probe`——它导入 `sounddevice` 会初始化 PortAudio，实测多花约 0.4s，必须在 `list_input_devices()` / `mic_meter_start()` 内按需导入。WebView2 用 `private_mode=False` + `storage_path=config 目录/.webview2` 复用持久 profile，比默认每次新建临时用户目录再快 0.2~0.4s。实测进程冷启动到窗口可见约 0.55s、页面 loaded 约 0.75s；已接近 pywebview 下限，所以热打开靠常驻窗口，不要再往首帧里塞重模块。
- 主界面常驻（`main_window_warm`，默认 true）：关窗只 `win.hide()`，UI 子进程和 WebView2 留在内存里，托盘/圆环再次打开约 10ms（预热后第一次约 0.13s，要载入完整页面）。后端 `main_window.show()` 先 `ui_window.show_existing()`：可见→前置；进程活着但隐藏→写 `.ui_main_show`（内容是 tab 名）+ `SetEvent` 唤醒；进程不存在才 `spawn_ui_main()`。UI 端 `_WindowHost.watch()` 等命名事件（1s 超时兜底轮询触发文件），并每秒检查后端 pid，后端退出/重启/更新时 `destroy()` 自杀，避免幽灵进程。
- 预热（`main_window_prewarm`，默认 true）：`main.py` 后端起来后延迟 6s 调 `main_window.prewarm()`，拉起 `spawn_ui_main(..., hidden=True)` 的隐藏窗口。预热只加载空白占位页，**不要加载设置页**——否则页面会在后台自动打开麦克风电平表；第一次真正显示时才 `load_html` 完整页面。两个开关都关掉就退回旧的“关窗即销毁”行为。
- 常驻窗口重新显示**不要整页 reload**：导航会拆掉未完成的 JS↔Python 回调，pywebview 的 `_returnValuesCallbacks` 解析旧 promise 时会抛 `JavascriptException`（尤其 `mic_meter_start` 首次 import sounddevice 要 0.4s，用户开窗后马上关就会踩到）。现在页面只载入一次，`present()` 显示后调 `window.__onShow(tab)` 增量刷新历史(`load_history`)、运行环境(`runtime_scan`)、词表(`load_wordlists`，只在 textarea 未被改动时覆盖)、开机自启(`read_autostart`)，并恢复 `__updTimer` 和麦克风探针。
- 关窗 `close_()` 先 `__suspend()`：停止页面定时器、立即 flush 两个词表（防 800ms 防抖没到就关窗丢改动），Python 侧 `mic_meter_stop()`。`_Api.mic_meter_start()` 用 `_is_visible` + `_meter_lock` 双保险，页面迟到的 start 不会在隐藏后又把麦克风打开。
- `closing` 事件（Alt+F4/任务栏关闭）是 `should_lock=True`，在 UI 线程同步执行；里面**不能同步 `win.evaluate_js()`**（会等 UI 线程处理 Invoke → 死锁）。必须丢到后台线程跑 `close_()`，然后立即 `return False` 取消本次关闭。另外**不要在 `shown` 事件里给隐藏窗口设置 `win.on_top`**：实测会永久卡住（`TopMost` setter 跨线程/隐藏窗口死锁）。建窗直接 `on_top=False`，靠后端 `focus_when_visible()` 在窗口出现后做 topmost 脉冲抢前台。
- 需要重启才生效的设置：关窗时 `dirty` → `api.restart()` + `api.close()`；后端 `_close_main_window()` 会结束 UI 进程，新后端不会再自动弹窗，下次点托盘是冷启动（和旧行为一致）。
- 启动自动弹主界面只发生在 `first_run`（`.launch_count == 0`）。下载完模型自我重启那一趟由 `_auto_restart_when_ready()` 先写一次性标记 `.open_main_after_restart`，新进程读取并消费它。不要改回「前两次启动都弹」，正常重启两次会莫名其妙连续弹设置窗。
- `start.ps1` 在拉起新后端前会关掉遗留的主界面子进程并清理 `.ui_main.pid`；`stop.ps1` 也会把 `saymore.ui.main_window` 一并停掉。常驻窗口虽有后端 pid 监视会自动退出，但硬杀/崩溃场景可能留下隐藏进程，启动前清理一次最稳，也避免「重开 start 看起来像又自动弹了设置窗」。
- 日志脱敏开关 `log_input_text`（设置 → 通用设置 → 日志记录输入文本，**默认开启**）：`main()` 在 `load_config()` 后调 `privacy.configure(...)`，进程级全局状态；关闭后所有记录用户输入的位置必须走 `saymore/privacy.py` 的 `redact()` / `redact_repr()`，统一替换为一个 `*`（不按长度展开）。当前覆盖：`main.transcribe` 的原始输出/丢弃原因、`_run_polish` 的过短整理结果、`focus.output_text` 的复制/粘贴结果、`ReminderMode._say` 的回复、`audio_log.save` 写进 `asr_log.jsonl` 的 text。新增任何打印识别/整理/提醒内容的日志时都要走这个模块，别再直接写原文。该开关读写 config，改动重启生效。
- 语音留存开关 `save_audio`（设置 → 通用设置 → 留存语音数据，**默认关闭**）：`transcribe()` 只有在开时才把 `(audio, sr, text, conf)` 攒进 `state["_seg_audio"]`，成功发送时 `flush_pending_audio()` 写 `logs/audio/YYYYMMDD/*.wav` + `asr_log.jsonl`；关闭后完全不落盘，也不建目录，已有旧文件不清理。约 1.9MB/分钟（16k/mono/16bit）。config_version 4 会把旧配置里自动补的 True 一次性迁成 False；用户在当前版本显式开启的值保留。别在别处绕过这个开关直接调 `audio_log.save()`。

## 绿色版打包

- 构建脚本 `build.ps1`、PyInstaller 配置 `saymore.spec`、入口 `run_saymore.py`、`requirements-runtime.txt` 都被 `.gitignore` 屏蔽（与 `installer/`、`BUILD.md` 一样只留本地）。需要重建时从历史提交 `777b3c1^` 取回，再按当前代码更新；不要假设公开仓库里有这些文件。
- 本机验证可 `.\build.ps1 -UseDevVenv`：直接用 `.venv`（已含运行时依赖）打包，省去新建 `.venv-build`。干净环境则不加参数，脚本会装 `requirements-runtime.txt`。
- PyInstaller 一律 **onedir**，不要改 onefile：程序资源约 520 MB，onefile 每次启动都解压到临时目录，启动慢且更容易被杀软拦。
- `saymore.spec` 里 uiautomation 的 `bin\*.dll` 必须用 `collect_data_files("uiautomation", includes=["bin/*.dll"])` 显式收。PyInstaller 会警告 “UIAutomationClient_VC140_X64.dll required via ctypes not found”，因为它是按 `__file__/bin` 运行时加载的，不看 ctypes 搜索路径；只要文件进了 `_internal/uiautomation/bin/` 就能用。`test` 启动日志里出现 `[screen_ctx] 屏幕切词完成` 即说明 UIAutomation 正常。
- 用户可见资源（`llama-cpp/`、`polish_lora/`、`silero_vad.onnx`、`saymore.ico`、`terms.txt`）由 `build.ps1` 复制到 `Saymore.exe` 同级，不要塞进 `_internal`；`saymore/paths.py` 的打包态 `PROJECT_ROOT` 就是 exe 目录。
- 精简绿色版默认不带 `models/`：首启走 `runtime_check` → `downloader` 自动下载 1.5 GB 模型。`-IncludeModels` 可打完整离线版。验证完整链路时不要真复制模型，用 `New-Item -ItemType HardLink` 把 `models/` 两个 gguf 硬链接进 `dist\Saymore\models\...`，测完删掉链接即可；日志出现 `llama-server 就绪` 即通过。
- `build.ps1` 含中文，必须保存为 **UTF-8 with BOM**；Windows PowerShell 5.1 会把无 BOM 的 UTF-8 当 ANSI 读，直接语法报错。用 `pwsh` 跑也一样要 BOM 才稳。
- 压缩优先用 `7z a -tzip -mcu=on`（本机 `C:\Program Files\7-Zip\7z.exe`），没有则回退 `tar.exe -a -c -f`。产物在 `dist/Saymore-Portable-<版本>.zip`，同时写 `.sha256.txt`。当前 1.2.3 精简版约 520 MB 目录 / 264 MB zip。
- **`-mcu=on` 不能省**：7-Zip 默认按系统代码页存中文文件名且不置 UTF-8 标志，资源管理器解压出来的「使用说明.txt」会变成乱码。验证方法：`Expand-Archive` 到临时目录后看顶层文件名，中文正常才算过。
- 发布前检查 zip 里没有 `config.json`、`logs/`、`.webview2/`、`models/*.part`、`typed_history`、`hotwords.*`；`build.ps1` 会在复制资源后清理这些，但换打包方式时要自己确认。
- 冒烟测试会往 `dist\Saymore` 写 `config.json`、`logs/`、`.webview2/`、`comtypes_cache/` 和模型硬链接；测完必须把这些全部删掉再重打 zip，否则会把本机配置/日志带进发布包。

## 已知待确认项

- `saymore/polish/local.py` 的 `_PROMPT_FILES` 指向 `polish_lora/deep_prompt.txt`，但仓库未跟踪该文件；选择「深度整理」时会回退到 `basic_prompt.txt`。改动深度整理相关功能前先确认这是否为预期。
