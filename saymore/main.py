"""Saymore 主程序 —— 常驻后台，按住快捷键期间录音，松开后转写并输入到当前焦点窗口。

引擎: Qwen3-ASR (本地, llama.cpp/Vulkan, 见 saymore/asr/llamacpp.py)
输出: 转写文本经剪贴板 + Ctrl+V 粘贴到光标处（对中文/Unicode 最可靠）
平台: Windows

入口: python -m saymore.main（一般由 start.ps1 拉起）
"""

# 开机自启诊断:在任何可能失败的 import(numpy/keyboard/pywebview 等)之前落一行
# 到 logs/boot.log,只用 stdlib。目的是分清三档故障:
#   ① 文件里根本没新增行 → Windows 没执行 Run 命令,或 python 解释器都没起来。
#   ② 只有 "loaded" 没有 "main() entered" → 后续 import 阶段崩了。
#   ③ "main() entered" 有,后续 voice_input-YYYY-MM-DD.log 里也有 "启动"
#       → 走到了正常流程,故障在业务代码里。
def _boot_marker(stage: str) -> None:
    import os as _os, sys as _sys, time as _t
    try:
        if getattr(_sys, "frozen", False):
            root = _os.path.dirname(_sys.executable)
        else:
            root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
        d = _os.path.join(root, "logs")
        _os.makedirs(d, exist_ok=True)
        with open(_os.path.join(d, "boot.log"), "a", encoding="utf-8") as f:
            ts = _t.strftime("%Y-%m-%d %H:%M:%S")
            f.write(f"[{ts}] {stage} frozen={getattr(_sys,'frozen',False)} "
                    f"exe={_sys.executable} argv={_sys.argv}\n")
    except Exception:
        pass


_boot_marker("main.py module loaded")

import json
import os
import queue
import re
import signal
import sys
import time
import threading
from pathlib import Path

import numpy as np
import keyboard

try:
    import opencc
except ImportError:
    opencc = None

import saymore.ui.panel as panel
import saymore.ui.style as ui_style
from saymore.config import SENTENCE_END, JA_KO_RE, load_config
from saymore.paths import CONFIG_PATH, _resolve
from saymore import privacy, runtime_check
from saymore.hotwords.learn import HotWords
from saymore.hotwords.screen import ScreenContext, assemble_context, make_llm_extractor
from saymore.reminder.mode import ReminderMode
from saymore.win.focus import output_text, focus_window, click_permission_button
from saymore.ui.overlay import run_overlay
from saymore.audio.capture import Recorder, build_vad
from saymore.win.ptt import PushToTalk, validate_key
from saymore.win.ui_window import pid_path, read_pid



def _close_main_window():
    """重启前把主窗口子进程一并关掉——它是 subprocess.Popen 出来的独立进程，
    不会跟着本进程退。按 UI 进程登记的 pid 定位，不能按窗口标题（外部同名窗口会被误杀）。
    找不到就静默跳过（本来就没开）。仅 Windows。"""
    if os.name != "nt":
        return
    pid = read_pid(CONFIG_PATH)
    if not pid:
        return
    try:
        import ctypes
        k = ctypes.windll.kernel32
        PROCESS_TERMINATE = 0x0001
        h = k.OpenProcess(PROCESS_TERMINATE, False, pid)
        if h:
            ended = k.TerminateProcess(h, 0)
            k.CloseHandle(h)
            if ended:
                pid_path(CONFIG_PATH).unlink(missing_ok=True)
                print("[info] 已关闭主窗口子进程（重启前）")
    except Exception as e:  # noqa: BLE001 兜底：关不掉不该拖累重启
        print(f"[warn] 关闭主窗口失败：{e}")

_BACKEND_LOCK = None  # 单例互斥量句柄,进程生命周期内必须挂着不释放


def main():
    _boot_marker("main() entered")
    # pythonw.exe（后台无控制台）下 stdout/stderr 为 None，任何 print 都会崩溃；
    # 重定向到按日切分的日志：logs/voice_input-YYYY-MM-DD.log，每行自动贴 HH:MM:SS.mmm
    # ——现有 print() 免改就带时间戳，便于事后定位哪一步慢。
    if sys.stdout is None or sys.stderr is None:
        from saymore.log_setup import install
        install(CONFIG_PATH.parent / "logs")
        print(f"===== 启动 =====")

    # 单实例守卫:两个后端同时跑会抢麦/托盘/config,乱套。命名互斥量按安装路径区分——
    # 开发版 (D:\Antigravity\...) 和打包版 (D:\Program Files (x86)\Saymore\) 允许并存,
    # 但同一路径下再启一个就直接退。
    from saymore.win.single_instance import acquire
    import hashlib
    global _BACKEND_LOCK
    # 不能用内置 hash():PYTHONHASHSEED 随机,两个进程会得出不同值 → 拿不到同一个锁。
    tag = hashlib.md5(str(CONFIG_PATH.parent).encode("utf-8")).hexdigest()[:12]
    _BACKEND_LOCK = acquire(f"Saymore.Backend.{tag}")
    if _BACKEND_LOCK is None:
        print(f"[info] 已有一个 Saymore 后端在跑({CONFIG_PATH.parent}),本进程退出")
        sys.exit(0)

    if os.name == "nt":  # 必须在本进程建任何窗口之前调用，否则托盘 toast 通知显示来源会是"Python"
        import saymore.ui.tray as tray
        tray.register_app_identity(CONFIG_PATH.parent / "saymore.ico")

    ready_marker = CONFIG_PATH.parent / ".ready"  # 存在=后台已在监听；悬浮窗/主界面靠它判断是否还在初始化
    ready_marker.unlink(missing_ok=True)

    # 首次启动(装完)自动弹主窗引导用户；之后只在「下载完模型自我重启」那一趟再弹一次，
    # 让用户知道已经就绪。这里只给首次启动开门，重启那一趟用一次性标记
    # .open_main_after_restart（由下载完成线程写），不再靠启动次数猜——否则用户正常
    # 重启两次会莫名其妙连续弹设置窗。
    launch_marker = CONFIG_PATH.parent / ".launch_count"
    try:
        _launch_n = int(launch_marker.read_text(encoding="utf-8").strip() or "0")
    except (OSError, ValueError):
        _launch_n = 0
    first_run = _launch_n == 0
    try:
        launch_marker.write_text(str(_launch_n + 1), encoding="utf-8")
    except OSError as e:
        print(f"[warn] 写 .launch_count 失败(不影响运行): {e}")
    open_after_restart = CONFIG_PATH.parent / ".open_main_after_restart"
    open_on_start = first_run
    if open_after_restart.exists():
        open_after_restart.unlink(missing_ok=True)
        open_on_start = True
    cfg = load_config()
    privacy.configure(cfg.get("log_input_text", True))  # 关闭后日志里不再出现识别/整理原文

    # 按住说话参数：按键写错时退回 caps lock，避免整个后端起不来。
    ptt_key = str(cfg.get("ptt_key") or "caps lock").strip()
    try:
        ptt_hold = max(0.0, float(cfg.get("ptt_hold_seconds", 0.3)))
    except (TypeError, ValueError):
        ptt_hold = 0.3
    try:
        ptt_key = validate_key(ptt_key)
    except ValueError as e:
        print(f"[warn] 按住说话按键配置无效（{e}），改用 caps lock")
        ptt_key, ptt_hold = "caps lock", 0.3

    # 悬浮窗延迟：录音开始后等麦克风真正采集再露脸，避免用户照提示抢先开口漏掉首字。
    try:
        overlay_delay = max(0.0, float(cfg.get("overlay_delay_seconds", 0.3)))
    except (TypeError, ValueError):
        overlay_delay = 0.3

    # 首启探测计算设备:装完第一次(device 还是默认的 auto)自动判断有没有 ≥4GB 独显,
    # 定成 GPU(cuda)或 CPU 写回 config——让设置界面如实显示已选项(下拉只有 GPU/CPU,
    # 匹配不上 auto)。只在第一次启动做,之后用户在设置里改就保留。
    if _launch_n == 0 and cfg.get("device") == "auto":
        from saymore import gpu_probe
        _picked = gpu_probe.detect_device()
        cfg["device"] = _picked
        try:
            _cur = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            _cur["device"] = _picked
            CONFIG_PATH.write_text(json.dumps(_cur, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
            print(f"[info] 首启探测计算设备 → {_picked}(已写入 config)")
        except (OSError, ValueError) as e:
            print(f"[warn] 写 device 到 config 失败(本次仍按 {_picked} 跑): {e}")

    # 运行环境检测：任一必需组件缺失（模型未下载/安装包被破坏）就不启动语音后端，
    # 只拉起悬浮窗+主界面引导用户去「运行环境」tab 补齐；补齐后重启即可（见后面 restart_trigger）。
    runtime = runtime_check.check(cfg)
    if not runtime["ready"]:
        print(f"[warn] 运行环境未就绪，缺失: "
              f"{[m['label'] for m in runtime['missing']]}")

    # 尽早建 state 并拉起悬浮圆环（独立线程）：不等模型/引擎初始化完才有画面。
    # 悬浮窗只靠 state 字典跟后面的初始化/识别逻辑通信，见 overlay.py。
    state = {"mode": "awake", "status": "idle", "quit": False,
             "last_activity": time.time(),
             "text_serial": 0,  # 每向面板加入一句识别原文 +1，供自动发送判断本轮是否有新内容
             "auto_send_serial": 0,  # 已处理过的自动发送批次，空按/发送失败后不会重复发旧缓存
             "nod_until": 0.0,  # 执行命令后让猫点头到此时刻
             "tok_in": 0, "tok_out": 0, "tok_time": 0.0,  # 最近一轮提醒 token 用量+时刻，悬浮窗飘字 10s 后淡出
             "levels": [],  # 最近若干帧麦克风音量(RMS)，供说话检测（猫左右张望）
             "recording": False,  # 当前是否处于按住录音中（麦克风只在此时打开）
             "overlay_show_at": 0.0,  # 悬浮窗最早可显示的时刻；录音开始时设为 now+延迟
             "backend_ready": False,  # 语音后台是否已就绪；悬浮窗据此显示"正在初始化"
             "runtime": runtime,  # 运行环境自检结果：{ready, missing, present}；未就绪时 overlay/panel 显示红色警告并锁输入
             "history_file": _resolve("typed_history"),  # 主界面「历史记录·语音输入」（按天分文件的目录）
             "reminders_log": str(Path(_resolve(cfg["reminders_file"])).with_name("reminders_log.jsonl")),
             "import_trigger": str(CONFIG_PATH.parent / ".import_trigger"),  # GUI 导入把选中路径写这、由本进程接住
             "restart_trigger": str(CONFIG_PATH.parent / ".restart_trigger"),  # 设置窗口要求重启生效，写这个文件触发
             "overlay_offset": cfg.get("overlay_offset"),  # 距工作区右下角距离；跨分辨率保持相对位置
             "capsule_offset": cfg.get("capsule_offset"),
             "overlay_size": cfg.get("overlay_size_px", 48),  # 标准逻辑直径；overlay 按显示器 DPI 换算
             "overlay_always_visible": bool(cfg.get("overlay_always_visible", False)),  # False=仅输入过程中显示
             "main_open": False,  # 主界面子进程是否开着；悬浮窗据此在设置页打开时显示
             "glass_cfg": {  # 玻璃面板外观参数传给 run_overlay（overlay 只依赖 state，不碰 cfg）
                 "tint": cfg.get("panel_tint", ui_style.PANEL_TINT),
                 "text_rgb": cfg.get("panel_text_rgb", ui_style.PANEL_TEXT_RGB),
                 "raw_text_rgb": cfg.get("panel_raw_text_rgb", ui_style.PANEL_RAW_TEXT_RGB),
                 "hint_text_rgb": cfg.get("panel_hint_text_rgb", ui_style.PANEL_HINT_TEXT_RGB),
                 "low_conf_rgb": cfg.get("panel_low_conf_rgb", ui_style.PANEL_LOW_CONF_RGB),
                 "width": panel.PANEL_W,
                 "font_size": cfg.get("panel_font_px"),
                 "max_h": cfg.get("panel_max_h", 480),
             }}
    # SIGINT(Ctrl+C) 只能在主线程注册；悬浮窗现在跑在独立线程里，不能像以前那样在 run_overlay
    # 内部注册（那会抛 ValueError: signal only works in main thread，且线程崩了没人看得见——
    # pythonw 无控制台，整个悬浮窗/托盘就悄无声息地没起来）。
    signal.signal(signal.SIGINT, lambda *_: state.__setitem__("quit", True))
    keyboard.add_hotkey("ctrl+shift+q", lambda: state.__setitem__("quit", True))
    overlay_thread = None
    if cfg.get("overlay", True):
        overlay_thread = threading.Thread(target=run_overlay, args=(state,), daemon=True)
        overlay_thread.start()

    # 自动更新：后台定时查 GitHub Release，提示走托盘气泡/菜单 + 主界面横条（见 updater.py）。
    # 放在两条分支（缺模型下载中 / 正常）分叉前，两边都能收到更新。
    def _show_main_for_update():
        import saymore.ui.main_window as main_window
        main_window.show(CONFIG_PATH, state["history_file"], state["reminders_log"],
                         state["import_trigger"], state["restart_trigger"])
    from saymore import updater
    updater.start(state, _close_main_window, _show_main_for_update)

    def _prewarm_main_window():
        """后端就绪后延迟预热隐藏主界面：开机后第一次点托盘也免 WebView2 冷启动。
        延迟几秒避开模型加载/首次下载的启动高峰；预热进程会跟随后端一起退出。"""
        if not (cfg.get("main_window_prewarm", True) and cfg.get("main_window_warm", True)):
            return
        time.sleep(6.0)
        if state["quit"]:
            return
        import saymore.ui.main_window as main_window
        main_window.prewarm(CONFIG_PATH, state["history_file"], state["reminders_log"],
                            state["import_trigger"], state["restart_trigger"])
    threading.Thread(target=_prewarm_main_window, daemon=True).start()

    if open_on_start:  # 装完第一次 / 下载完模型重启那一趟：自动拉起主界面，别让用户找不到入口
        print("[info] 自动打开主界面。")
        import saymore.ui.main_window as main_window
        # 首启若运行环境未就绪，直接落到运行环境 tab；否则默认设置 tab
        _tab = "runtime" if not runtime["ready"] else "settings"
        main_window.show(CONFIG_PATH, state["history_file"], state["reminders_log"],
                         state["import_trigger"], state["restart_trigger"], tab=_tab)

    # 运行环境未就绪：静默后台下载，面板显示进度让用户知情，但不起 llama-server / worker
    # ——没模型就没法转写。下载全成功即写 restart_trigger 自我重启换新进程干净起后端。
    if not runtime["ready"]:
        from saymore import downloader
        network_missing = [m for m in runtime["missing"] if m.get("network")]
        # 内置项缺失（安装包被破坏）—— 无法自愈，拉主界面让用户重装
        if any(not m.get("network") for m in runtime["missing"]) or not network_missing:
            print(f"[warn] 有安装包内置组件缺失，需重装：{[m['label'] for m in runtime['missing'] if not m.get('network')]}")
            if not open_on_start:
                import saymore.ui.main_window as main_window
                main_window.show(CONFIG_PATH, state["history_file"], state["reminders_log"],
                                 state["import_trigger"], state["restart_trigger"], tab="runtime")
        # 逐项启后台下载（downloader.start 各自开线程，非阻塞）
        for item in network_missing:
            urls = item.get("urls") or []
            if not urls:
                print(f"[warn] {item['label']} 无下载源，跳过（请填 runtime_check.py 的 _HF_REPO/_MS_REPO）")
                continue
            downloader.start(item["key"], urls, Path(item["path"]))
            print(f"[info] 已启动后台下载：{item['label']}")

        # ── 与主窗口子进程的文件 IPC ───────────────────────────
        # 主窗口是独立子进程，看不到本进程的 downloader._TASKS。用两个文件传状态：
        # 1) .download_status.json：本进程每 1s 覆写，主窗口 API 读取供进度条渲染
        # 2) .download_control.json：主窗口写触发（暂停/继续），本进程接住调 downloader
        status_file = CONFIG_PATH.parent / ".download_status.json"
        control_file = CONFIG_PATH.parent / ".download_control.json"
        keys_to_items = {m["key"]: m for m in network_missing}

        def _status_writer():
            while not state["quit"]:
                try:
                    payload = {"tasks": downloader.progress(), "ts": time.time()}
                    tmp = status_file.with_suffix(".json.tmp")
                    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                    tmp.replace(status_file)  # 原子替换，避免主窗口读到半截 JSON
                except Exception as e:  # noqa: BLE001 守护线程别被单次异常杀死
                    print(f"[warn] 写下载状态失败：{e}")
                time.sleep(1)
        threading.Thread(target=_status_writer, daemon=True).start()

        def _control_watcher():
            control_file.unlink(missing_ok=True)  # 清残留
            while not state["quit"]:
                try:
                    if control_file.exists():
                        data = json.loads(control_file.read_text(encoding="utf-8"))
                        control_file.unlink(missing_ok=True)
                        action = data.get("action")
                        key = data.get("key")
                        item = keys_to_items.get(key)
                        if action == "cancel":
                            downloader.cancel(key)
                            print(f"[info] 主窗口请求暂停：{key}")
                        elif action == "start" and item:
                            downloader.reset(key)  # 上次若 cancelled/error，清 STATE 再重启（.part 保留续传）
                            downloader.start(key, item.get("urls") or [], Path(item["path"]))
                            print(f"[info] 主窗口请求下载：{key}")
                except Exception as e:  # noqa: BLE001
                    print(f"[warn] 下载控制处理出错：{e}")
                time.sleep(0.3)
        threading.Thread(target=_control_watcher, daemon=True).start()

        # 全部下载完成后：写 restart_trigger 让本进程退出+新进程接班（新进程走 ready 分支正常启）
        def _auto_restart_when_ready():
            keys = [m["key"] for m in network_missing]
            while not state["quit"]:
                time.sleep(2)
                progress = downloader.progress()
                # 有任一项没成功（还在跑/失败/取消）就继续等；用户可从主界面手动重试失败项
                if all(progress.get(k, {}).get("state") == "done" for k in keys):
                    print("[info] 所有模型下载完成，重启接班…")
                    # 一次性标记：重启后的新进程据此自动弹一次主界面，告诉用户已就绪
                    open_after_restart.write_text("1", encoding="utf-8")
                    Path(state["restart_trigger"]).write_text("1", encoding="utf-8")
                    return
        threading.Thread(target=_auto_restart_when_ready, daemon=True).start()

        # restart 触发监视：接住 _auto_restart_when_ready 或用户手动点"重启程序"的信号
        def _restart_watcher():
            trigger = Path(state["restart_trigger"])
            trigger.unlink(missing_ok=True)
            while not state["quit"]:
                try:
                    if trigger.exists():
                        trigger.unlink(missing_ok=True)
                        print("[info] 收到重启信号，拉起新进程接班…")
                        _close_main_window()  # 关掉可能还开着的主窗口子进程，避免遗留旧页面
                        from saymore.proc import spawn_backend
                        spawn_backend()
                        state["quit"] = True
                except Exception as e:  # noqa: BLE001
                    print(f"[warn] 重启触发处理出错：{e}")
                time.sleep(0.5)
        threading.Thread(target=_restart_watcher, daemon=True).start()

        if overlay_thread is not None:
            overlay_thread.join()
        return

    # llama.cpp 后端：llama-server 常驻本地(Vulkan GPU)，HTTP 转写，见 asr_llamacpp.py
    from saymore.asr.llamacpp import LlamaASR
    # 整理 LoRA：合一 multi LoRA 挂给 llama-server——一个进程内 转写 + 四风格整理
    # （保守/深度/邮件/00后 同一 adapter，靠 system 切人格；finetune/ROUNDS.md multi 轮）。
    _loras = {}
    import saymore.polish.local as _lc  # find_gguf 只做 gguf 定位
    _want = []
    if cfg.get("local_polish"):
        if _lc.find_gguf("multi-lora.gguf"):
            _want.append(("multi", "multi-lora.gguf"))
        else:  # 回滚到老双人格（multi-lora.gguf 被移走时）
            _want += [("basic", "polish-lora.gguf"), ("deep", "deep-lora.gguf")]
    _want.append(("reminder", "reminder-lora.gguf"))  # 提醒人格：与整理开关无关，提醒走本地就得挂（ROUNDS.md K1）
    _want.append(("extract", "extract-lora.gguf"))  # 屏幕提词人格：独立 LoRA，挑"不常见词"（ROUNDS.md M1）；缺文件则 extract() 退回已挂人格
    for _role, _fn in _want:
        _g = _lc.find_gguf(_fn)
        if _g:
            _loras[_role] = _g
    _dev = cfg.get("device", "auto")
    if _dev == "auto":  # 兜底:正常首启已在上面解析并写回 concrete,这里只应对手改回 auto 的情况
        from saymore import gpu_probe
        _dev_resolved = gpu_probe.detect_device()
        print(f"[info] device=auto → 检测结果: {_dev_resolved}")
    else:
        _dev_resolved = _dev
    _ngl = 0 if _dev_resolved == "cpu" else 99  # cuda 用 GPU(-ngl 99)；cpu 强制纯 CPU(慢约 2 倍)
    llama_asr = LlamaASR(
        exe=_resolve(cfg["llama_server_exe"]),
        model=_resolve(cfg["gguf_model"]),
        mmproj=_resolve(cfg["gguf_mmproj"]),
        port=cfg.get("llama_port", 8901),
        ngl=_ngl,
        loras=_loras,
    )
    import atexit
    atexit.register(llama_asr.stop)  # 程序退出连带停 llama-server 释放显存
    def vram():
        return ""
    def load_model():
        if not llama_asr.alive():
            print(f"启动 llama-server ({Path(cfg['gguf_model']).name}, Vulkan) ...")
            _t = time.time()
            llama_asr.start()
            print(f"llama-server 就绪 ({time.time()-_t:.1f}s)。")
        state["asr_loaded"] = True
        return llama_asr

    state["asr_loaded"] = False
    _warm_lock = threading.Lock()

    def warm_model_async():
        """后台加载模型。启动时直接调；首次录音再调一次兜底（加载失败时重试）。
        已加载或已有加载线程在跑则直接返回，避免重复拉起 llama-server。"""
        with _warm_lock:
            if state.get("asr_loaded") or state.get("warming"):
                return
            state["warming"] = True
            state["warming_start"] = time.time()

        def _run():
            try:
                load_model()
            except Exception as e:  # noqa: BLE001 加载失败不拖垮后端，首次录音还会重试
                state["warn"] = (f"模型加载失败：{e}", time.time() + 30)
                print(f"[error] 模型加载失败：{e}")
            finally:
                state["warming"] = False
        threading.Thread(target=_run, daemon=True, name="saymore-model-warmup").start()

    warm_model_async()  # 启动后立即后台加载，不等第一次说话

    converter = None
    if cfg["simplified"]:
        if opencc is not None:
            converter = opencc.OpenCC("t2s")
        else:
            print("[warn] 未安装 opencc，无法转简体（pip install opencc）")

    # 热词自学习：真正发送时记最终文本，空闲且没在录音时走本地 llama-server(extract 人格)切词；
    # 记录最近出现时间和累计次数，双榜名次融合写 hotwords.txt。单轮字数封顶 1500、超时 8s。
    # 缺 extract LoRA 就停用自学习并响亮告警：借整理人格切词只会吐空/乱词（08-09~09-22 曾因此静默失败 6 周）
    if "extract" not in _loras:
        print("[error] 未找到 polish_lora/extract-lora.gguf，热词自学习已停用（屏幕提词退回借整理人格）")
    hotwords = HotWords(_resolve,
        (lambda system, text: llama_asr.extract(text, system, role="extract",
                                                 timeout=30, max_tokens=256))
        if "extract" in _loras else None)
    # 屏幕上下文热词：后台抓前台窗口文字，交本地 llama-server 提术语，转写时拼进偏置。
    screen_extractor = make_llm_extractor(
        # max_tokens 64：32 只够吐 6~11 个词，份额上限形同虚设；提词只在停顿 >7s 后跑，多解码约 1s 可接受
        lambda system, text: llama_asr.extract(text, system, role="extract", max_tokens=64),
        topn=cfg.get("screen_bias_max_terms", 20))
    screen_ctx = ScreenContext(screen_extractor)

    # 上下文偏置：命令词(send_words 等) + 屏幕热词 + 静态术语表(qwen_context_file)
    # + 自学习历史热词(hotwords.txt) 拼成 context 喂给 Qwen3-ASR。份额分配全部读配置：
    #   命令词：全进，不占份额（短命令刚需）
    #   屏幕：screen_bias_max_terms 硬封顶
    #   静态术语：static_bias_max_terms 硬封顶
    #   历史热词：无 cap 排最末——静态没填满、跨组去重省下的名额自动下放给历史，把总量吃满 bias_total
    # 总量封顶防稀释注意力+拖慢。屏幕热词实时变故每次现拼；两个文件按 mtime 缓存词表，改了自动重载。
    # 输出顺序 命令→静态→历史→屏幕：热词前缀不变时 llama-server 复用 KV 缓存，词数几乎不影响速度；
    # 屏幕词最常变，排最后，变了只重算它那一小段。
    command_words = [
        w for k in ("send_words", "confirm_words", "undo_words",
                     "clear_words", "polish_words", "quit_words",
                     "reminder_enter_words", "reminder_to_dictation_words")
        for w in cfg.get(k, [])]
    static_path = None
    cf = cfg.get("qwen_context_file", "")
    if cf:
        static_path = _resolve(cf)
    history_path = hotwords.txt_file
    file_cache = {"key": None, "static": [], "history": []}
    bias_total = cfg.get("bias_max_terms", 150)
    screen_cap = cfg.get("screen_bias_max_terms", 20)
    static_cap = cfg.get("static_bias_max_terms", 15)

    def _lines(p):
        return [ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]

    def get_qwen_context():
        ps = [p for p in (static_path, history_path) if p and p.exists()]
        key = tuple((str(p), p.stat().st_mtime) for p in ps)
        if key != file_cache["key"]:
            file_cache["static"] = _lines(static_path) if static_path and static_path.exists() else []
            file_cache["history"] = _lines(history_path) if history_path and history_path.exists() else []
            file_cache["key"] = key
        groups = [
            (None, command_words),                                    # 命令词：优先全进，不占份额
            (screen_cap, screen_ctx.terms_str().split("\n")),         # 屏幕：硬封顶 screen_cap
            (static_cap, file_cache["static"]),                       # 静态术语：剩余的一半
            (None, file_cache["history"]),                            # 历史：无 cap，吃剩余到 bias_total
        ]
        return assemble_context(groups, bias_total, emit_order=[0, 2, 3, 1])

    language = cfg.get("language") or None
    if isinstance(language, str) and language.lower() in ("zh", "zh-cn", "chinese"):
        language = "Chinese"  # Qwen 用英文语言名，把常见的 zh 别名归一化

    print(f"按住 {ptt_key} 超过 {ptt_hold:g}s 开始录音，松开停止（听写时说「提醒/命令」进提醒模式）。")
    print("空闲时不占用麦克风；Ctrl+Shift+Q 退出。")

    seg_queue = queue.Queue()
    # 屏幕热词后台扫描：没在录音 + 距上次说话空闲 >7s 才提词——正说话/录音时不扫，免得提词请求
    # 和转写/整理抢 llama-server 单槽把转写拖慢；转写只读它的缓存，绝不主动进识别链路。
    # 门设 7s(>单次提词耗时)：让提词只在明确停顿后启动，几乎不会跑进下一句转写。
    screen_ctx.start(lambda: not state["quit"] and not state.get("recording")
                     and time.time() - state["last_activity"] > 7)

    def transcribe(audio):
        """转写一句，返回简体文本；无有效语音返回 None。"""
        peak = float(np.abs(audio).max()) if audio.size else 0.0
        # 峰值过低 = 持续背景噪音（说话峰值一般 0.2+），直接跳过不送识别：省 CPU、不顶高内存
        if peak < cfg.get("min_speech_peak", 0.12):
            print(f"（峰值 {peak:.3f} 过低，疑似背景噪音，跳过 {audio.size / cfg['sample_rate']:.1f}s）")
            return None
        print(f"○ 转写中 ({audio.size / cfg['sample_rate']:.1f}s, 峰值 {peak:.3f}){vram()}...")
        # Qwen3-ASR 对 VAD 裁得很紧的极短片段（~0.5s、语头无前导静音）常吐空串——补静音给它上下文
        sr = cfg["sample_rate"]
        # 上下文偏置只喂给"长段"（听写）：命令词天生短(<1s)，塞一大坨热词/术语反把短命令带偏还拖慢；
        # 长段才吃全套偏置越用越准。按 padding 前的真实语音时长切，短段裸跑。阈值 command_bias_max_seconds。
        # 屏幕热词已在 get_qwen_context 内按优先级并入，短段裸跑。
        bias_ctx = get_qwen_context() if audio.size / sr >= cfg.get("command_bias_max_seconds", 1.2) else ""
        if audio.size < sr:
            pad = np.zeros(int(0.25 * sr), dtype=np.float32)
            audio = np.concatenate([pad, audio, pad])
        _t0 = time.perf_counter()
        try:
            asr = load_model()  # 启动时已后台加载；若启动加载失败，这里同步重试一次
            text, conf = asr.transcribe(
                audio, cfg["sample_rate"],
                context=bias_ctx, language=language,
            )
        except Exception as e:
            print(f"[error] 转写失败: {e}")
            return None
        conf_s = f" 置信度 {conf:.3f}" if conf is not None else ""
        print(f"   原始输出={privacy.redact_repr(text)} [推理 {time.perf_counter()-_t0:.2f}s{conf_s}]{vram()}")
        # 非语音时模型易幻觉出孤立标点（如"！"）；无任何文字/数字则丢弃
        if not re.search(r"[\w一-鿿]", text):
            print(f"（无有效语音，已忽略：{privacy.redact_repr(text)}）")
            return None
        # 只说中英文：整句被误识别成日文假名/韩文，丢弃（绝不粘出日韩文）
        if cfg.get("asr_zh_en_only", True) and JA_KO_RE.search(text):
            print(f"（疑似误识别为日/韩文，已丢弃：{privacy.redact_repr(text)}）")
            return None
        # 置信度太低=大概率听岔了：请对方重说，别把猜的字上屏。
        # 催办监听态不提示（那本来就只认应答词，噪音低置信是常态，提示了反而吵）
        if conf is not None and conf < cfg.get("asr_min_confidence", 0.6):
            print(f"（置信度 {conf:.3f} 低于阈值 {cfg.get('asr_min_confidence', 0.6)}，已丢弃：{privacy.redact_repr(text)}）")
            if not reminder.nagging:
                state["warn"] = ("没听清，麻烦再说一遍。", time.time() + 5)
            return None
        if converter is not None:
            text = converter.convert(text)
        if cfg.get("save_audio", False):
            state["_seg_audio"] = (audio, sr, text, conf)  # 先攒着，只有真正发送才落盘（见 flush_pending_audio）；没发送/回退则丢弃，不留噪音
        return text

    send_words = set(cfg.get("send_words", []))
    auto_enter = cfg.get("auto_enter", False)
    auto_polish = bool(cfg.get("auto_polish", True))  # 发送前是否先整理；与 local_polish（模型开关）独立
    auto_send = bool(cfg.get("auto_send", True))  # 松开按键后是否自动发送到光标；关闭则只攒在面板，等发送指令词/按钮
    confirm_words = set(cfg.get("confirm_words", []))
    undo_words = set(cfg.get("undo_words", []))
    clear_words = set(cfg.get("clear_words", []))
    polish_words = set(cfg.get("polish_words", []))
    quit_words = set(cfg.get("quit_words", []))
    reminder_enter_words = set(cfg.get("reminder_enter_words", []))
    # 提醒解析走本地 reminder 人格（挂在 llama_asr 上）；非 qwen_gguf 引擎无 llama_asr，传 None
    reminder = ReminderMode(cfg, _resolve, locals().get("llama_asr"))
    reminder.on_busy = lambda b: state.update(llm_busy=b)  # 解析期间悬浮窗显示"处理中"

    def _show_reminder(text):
        """提醒模式原本要朗读的内容改为显示在悬浮面板（程序已不再发任何语音）。"""
        if text:
            state["warn"] = (text, time.time() + 15)
    reminder.on_say = _show_reminder
    focus_title = cfg.get("focus_window_title", "")
    focus_input = cfg.get("focus_input_name", "")

    def confirm_quit():
        """弹出 确认/取消 对话框，确认后置 quit 让主循环退出。阻塞当前 worker 线程，无妨。"""
        import saymore.ui.style as ui_style
        if ui_style.confirm("退出确认", "确认退出语音输入？", ok="退出", danger=True):
            state["quit"] = True
            print("[done] 用户确认退出")
        else:
            print("[info] 已取消退出")

    def flush_pending_audio():
        """把攒着的(音频,转写)对落盘：只在真正发送时调，给端到端微调攒同分布数据，见 audio_log.py。
        落盘后 hist_audio_n 记的计数全部作废（对应音频已不在 pending_audio 里），清零，
        防止之后回退到发送前的旧句时，误删发送后新攒的无关音频。"""
        pa = state.pop("pending_audio", None)
        n_list = state.get("hist_audio_n")
        if n_list:
            n_list[:] = [0] * len(n_list)
        if not pa:
            return
        import saymore.audio.log as audio_log
        for a, sr, t, c in pa:
            audio_log.save(a, sr, t, c)

    def _send_buffer_impl():
        """语音命令与标题栏按钮共用发送流程，统一检查焦点、整理和记录。"""
        state["nod_until"] = time.time() + 0.9  # 执行命令：猫点头致意
        # 前置探测：前台窗口若找不到输入框（焦点在任务栏/桌面等），提示用户重定位，
        # 不动面板缓存——避免把文字粘到"无关焦点"造成静默丢失。
        if not focus_window(focus_title, focus_input):
            warn_msg = "没找到输入框，请先把光标放进输入框后再说话。"
            state["warn"] = (warn_msg, time.time() + 15)  # 面板红字提示 15 秒后自动消失
            print("[info] 前台窗口未找到输入框，未发送；面板缓存保留，请点入输入框后重试")
            return True
        state["warn"] = None  # 找到了输入框：清掉上次可能留下的红字警告
        sent = True
        if state.get("panel") is not None:
            sent = state["panel"].flush_all(polish=auto_polish)  # 按配置决定整理还是原文回填，再回车
        state["send_phase"] = "sending"
        if not sent:  # 整块置信度不足：扣下不发也不按回车，缓存原样留着，等下一轮/用户重说覆盖
            if not reminder.nagging:
                state["warn"] = ("这句没整理好，麻烦再说一遍。", time.time() + 5)
            print("[info] 整理置信度不足，已扣下未发送")
            return True
        flush_pending_audio()
        focus_window(focus_title, focus_input)
        if auto_enter:
            keyboard.send("enter")
        # 真正发送了才算数：这一刻才写历史/热词。缓存窗口本身可编辑，回填进输入框的文本
        # （last_filled，含用户在面板里的手改）就是最终版，直接拿来写历史，不再回读输入框。
        # 只静默超时/噪音误触发都不会走到这里，不会污染历史。
        send_text = state.get("last_filled", "").strip()
        if send_text:
            hotwords.record(send_text)
        print(f"[done] 发送（{'回车' if auto_enter else '不回车'}）")
        return True

    def send_buffer():
        """语音和按钮发送时都锁定缓存窗，结束或失败后恢复操作。"""
        state["panel_sending"] = True
        state["send_phase"] = "polishing" if auto_polish else "sending"
        try:
            return _send_buffer_impl()
        finally:
            state["panel_sending"] = False
            state["send_phase"] = None

    def run_global_command(cmd):
        """整句命令在听写/提醒两种模式下都生效：命中即执行并返回 True，否则 False。"""
        if cmd in send_words:
            return send_buffer()
        if cmd in confirm_words:
            state["nod_until"] = time.time() + 0.9
            click_permission_button(focus_title)  # 优先"总是允许"，否则"允许一次"
            return True
        if cmd in polish_words:
            state["nod_until"] = time.time() + 0.9  # 执行命令：猫点头致意
            if state.get("panel") is not None:
                state["panel"].trigger_polish_now()
                print("[done] 语音命令：立即触发整理")
            return True
        if cmd in quit_words:
            confirm_quit()
            return True
        return False

    def _run_polish(text, mode):
        """按 mode（小范围整理/深度整理）跑一遍本地整理，返回 (整理文本, 置信度|None)。
        走 llama-server + 整理 LoRA（GPU 亚秒级，与转写同进程）。"""
        if not cfg.get("local_polish") or not llama_asr.lora:
            return text, None
        # 太短且无句读的整段（如只说了个"嗯"）不进 LLM：小 LoRA 对超短输入会
        # 幻觉出提示词模板，输出一堆"看着像整理结果"的东西。
        core = text.strip()
        if len(core) < 5 and not any(c in core for c in "，。！？、,.!?;；：:"):
            return text, None
        import saymore.polish.local as local_polish  # 取该 mode 的提示词（训推一致：合一 LoRA 靠 system 切人格）
        # 合一 multi 挂着就恒走它（四风格同一 adapter）；回滚到老双人格时才按 mode 分 deep/basic。
        role = "multi" if "multi" in llama_asr.loras else ("deep" if mode == "深度整理" else "basic")
        try:
            out, conf = llama_asr.polish(text, system=local_polish.system_for(mode), role=role)
        except Exception as e:
            print(f"[warn] llama-server 整理失败，原样回填: {e}")
            return text, None
        # 保险：长段整理后不到一半 → 多半是模型把口述内容当指令执行了（如"以X为标题写篇文章"
        # 只吐回标题），宁可不整理也别吞话。代价：改口删掉大段前文的正常整理也会被退回原文。
        if len(core) >= 30 and len(out.strip()) < len(core) * 0.5:
            print(f"[warn] 整理结果过短（{len(core)}字→{len(out.strip())}字），疑似丢内容，退回原文: {privacy.redact_repr(out)}")
            return text, None
        return out, conf

    def commit_text(text):
        """整理后的整段文字回填输入框，登记回退栈。由 TextBuffer 触发（发送/输入 命令都会走到这）。
        只回填，不写历史文件——历史/热词要等真正「发送」了才算数，见 run_global_command。"""
        # 整理结果原样回填,不自动补任何标点——邮件模式落款后面补个句号很丑,
        # 保守/00后 也没必要每段末尾都硬塞句号,让整理模型自己决定该有什么标点。
        output_text(text, cfg["paste"], focus_title, focus_input)
        hist = state.setdefault("history", [])
        hist.append(text)  # 入栈，供"回退"逐句删除
        del hist[:-20]  # ponytail: 只留最近 20 句，防无限增长
        # 这批未落盘音频有几段一并记下（与 hist 同步出入栈），供"输入"后不接着发送、
        # 直接整段回退时，精确丢弃这一批对应的音频，而不是不删/错删发送后新攒的音频
        n_list = state.setdefault("hist_audio_n", [])
        n_list.append(state.pop("_uncommit_audio_n", 0))
        del n_list[:-20]
        state["last_filled"] = text  # 缓存窗口回填进输入框的最终文本，发送时直接写历史/热词

    buffer = panel.TextBuffer(
        polish=_run_polish, paste=commit_text,
        immediate=not cfg.get("panel", True),
        min_confidence=cfg.get("polish_min_confidence", 0.6),
        polish_mode=cfg.get("polish_mode", "小范围整理"),
    )
    state["panel"] = buffer  # 供悬浮窗渲染面板文字

    def emit(text):
        """整句是命令词则执行动作；否则替换后攒进面板缓冲（不立刻粘贴）。"""
        cmd = text.strip().strip(SENTENCE_END + " ")
        if run_global_command(cmd):
            return
        if cmd in reminder_enter_words:  # 听写模式下的一句命令词，切进提醒对话模式
            state["mode"] = "reminder"
            state["last_activity"] = time.time()
            print("✓ 进入提醒模式…")
            reminder.greet()
            return
        if cmd in undo_words:
            state["nod_until"] = time.time() + 0.9  # 执行命令：猫点头致意
            if buffer.undo():  # 面板里还有没回填的句子：直接丢最后一句（没粘出去，无需退格）
                pa = state.get("pending_audio")
                if pa:
                    pa.pop()  # 音频缓存跟着弹一条，与面板缓冲对齐
                state["_uncommit_audio_n"] = max(0, state.get("_uncommit_audio_n", 0) - 1)
                print("[done] 回退：已删除面板里未回填的最后一句")
                return
            hist = state.setdefault("history", [])
            if hist:
                last = hist.pop()  # 面板空了才退已回填的：逐句出栈，可连续回退多次
                n_list = state.get("hist_audio_n")
                n = n_list.pop() if n_list else 0
                if n:  # 这一批（说过"输入"但没发送）对应的音频还在内存里，一并丢弃；已发送的 n 已被清零，不会误删
                    pa = state.get("pending_audio")
                    if pa:
                        del pa[-n:]
                focus_window(focus_title, focus_input)
                for _ in range(len(last)):
                    keyboard.send("backspace")  # ponytail: 1 字符=1 退格，富文本/输入法候选态可能不准
                print(f"[done] 回退，已删除上一句 {len(last)} 字（剩 {len(hist)} 句可回退）")
            else:
                print("[info] 无可回退的内容")
            return
        if cmd in clear_words:  # 整段重置：面板缓存和对应音频全丢，不留任何历史/热词/音频痕迹
            state["nod_until"] = time.time() + 0.9  # 执行命令：猫点头致意
            buffer.clear()
            state.pop("pending_audio", None)
            n_list = state.get("hist_audio_n")
            if n_list:
                n_list[:] = [0] * len(n_list)  # 对应计数作废，防止之后回退误删新音频
            state["_uncommit_audio_n"] = 0
            print("[done] 清空：面板缓存已重置")
            return
        buffer.add(text)  # 只攒识别原文；发送时按 auto_polish 决定是否整理
        state["text_serial"] = state.get("text_serial", 0) + 1  # 标记本轮有新文字，供自动发送判断
        seg = state.pop("_seg_audio", None)  # 这句的音频跟着进待落盘缓存；命令词不走到这，不会被留存
        if seg:
            state.setdefault("pending_audio", []).append(seg)
            state["_uncommit_audio_n"] = state.get("_uncommit_audio_n", 0) + 1  # 供 commit_text 记这批有几段，回退整段时精确对齐

    def handle_reminder_turn(text):
        """提醒模式下收一句：退出词即时响应，否则攒进缓冲、等停顿够久由 idle_watcher 合并送 LLM。"""
        cmd = text.strip().strip(SENTENCE_END + " ")
        if reminder.is_to_dictation(cmd):  # 切回听写：直接进听写态继续打字
            reminder.clear()
            state["mode"] = "awake"
            state["status"] = "awake"
            state["last_activity"] = time.time()
            print("✓ 语音命令：切回听写模式。")
            state["warn"] = ("好的，切回听写。", time.time() + 5)
            return
        if cmd in send_words:  # 提醒模式："发送"=立刻把已攒的话送 LLM，不等停顿超时
            flush_reminder_buffer()
            return
        if cmd in quit_words:
            confirm_quit()
            return
        if state.get("llm_busy"):
            # 上一条还在调大模型：直接丢弃这句不入缓冲，只提示用户稍候（4s 内只提示一次）
            now = time.time()
            if now - state.get("busy_ack_time", 0) > 4:
                state["busy_ack_time"] = now
                state["warn"] = ("正在处理上一条，请稍等。", time.time() + 5)
            return
        state.setdefault("rbuf", []).append(text)

    def flush_reminder_buffer():
        """停顿够久，把攒的散句拼成一整句送 LLM；先清空缓冲再调，免得处理那几秒新来的段被旧 turn 带走。"""
        buf = state.get("rbuf")
        if not buf:
            return
        state["rbuf"] = []
        reminder.handle_turn("".join(buf))
        state["last_activity"] = time.time()  # 静默超时从「答完」起算，不被慢 LLM 吃掉

    def handle_nag_turn(text):
        """催办期间按住说话：只听"知道了"等应答词就停催办；其余全忽略，
        这样麦克风录进的环境噪音不会被打字或送 LLM。"""
        cmd = text.strip().strip(SENTENCE_END + " ")
        if reminder.is_ack(cmd):
            reminder.stop_nag()  # 回一声确认

    panel_send = object()
    utterance_end = object()  # 一轮按住说话的结束标记，worker 转写完本轮全部分段后处理

    def request_panel_send():
        if not state.get("panel_sending"):
            state["panel_sending"] = True
            state["send_phase"] = "polishing" if auto_polish else "sending"
            state["last_activity"] = time.time()
            seg_queue.put(panel_send)  # 与语音按同一队列串行执行，不阻塞界面动画。

    state["send_panel"] = request_panel_send

    def auto_send_after_utterance():
        """一轮按住说话转写完成：本轮有新文字就自动整理/原文发送到光标处。
        用序列号而不是看面板是否非空：空按、命令清空、发送失败后都不会重复发旧缓存。
        auto_send 关闭时不发送，文字留在面板，等发送指令词或标题栏按钮手动触发。"""
        if not auto_send:
            return
        serial = state.get("text_serial", 0)
        if serial <= state.get("auto_send_serial", 0):
            return
        state["auto_send_serial"] = serial
        pbuf = state.get("panel")
        if (state["mode"] != "awake" or reminder.nagging
                or state.get("panel_editing") or pbuf is None
                or not pbuf.text.strip()):
            return
        try:
            send_buffer()
        except Exception as exc:  # noqa: BLE001 自动发送失败不能杀死 worker
            print(f"[error] 自动发送失败：{exc}")
            state["warn"] = ("自动发送失败，请检查输入框后重试。", time.time() + 15)

    def worker():
        while True:
            seg = seg_queue.get()
            if seg is utterance_end:
                auto_send_after_utterance()
                state["status"] = "awake" if state.get("recording") else "idle"
                state["last_activity"] = time.time()
                continue
            if seg is panel_send:
                try:
                    if state.get("panel") is not None and state["panel"].text.strip():
                        send_buffer()
                except Exception as exc:
                    print(f"[error] 标题栏发送失败：{exc}")
                    state["warn"] = ("发送失败，请检查输入框后重试。", time.time() + 15)
                finally:
                    state["panel_sending"] = False
                    state["send_phase"] = None
                    state["last_activity"] = time.time()
                continue
            if seg is None:
                return
            if state.get("panel_editing"):
                continue  # 面板编辑中不接受语音输入，这段识别结果直接丢弃
            state["status"] = "transcribing"
            text = transcribe(seg)
            if text is not None:
                if reminder.nagging:
                    handle_nag_turn(text)  # 催办期间：只接"知道了"，其余（含环境噪音）一律忽略
                elif state["mode"] == "reminder":
                    handle_reminder_turn(text)
                else:
                    emit(text)
                state["last_activity"] = time.time()
            state["status"] = "awake" if state.get("recording") else "idle"

    def idle_watcher():
        """空闲期维护：合并提醒散句、回落悬浮窗状态、补做热词学习。

        不再自动休眠或卸载模型：麦克风只在按住说话期间打开，空闲时应用只是常驻。"""
        while not state["quit"]:
            time.sleep(0.5)
            # 提醒模式：松开按键后，从「话音落」算停顿，超阈值就把攒的散句合并送 LLM。
            if state["mode"] == "reminder" and state.get("rbuf") \
                    and not state.get("recording") and not state.get("speaking") \
                    and seg_queue.empty() and state["status"] != "transcribing" \
                    and time.time() - state.get("last_seg_time", 0) > cfg.get("reminder_flush_seconds", 2.0):
                flush_reminder_buffer()
            # 热词学习只在明确空闲时做，避免和下一次录音/识别抢 llama-server。
            if (state.get("asr_loaded") and not state.get("recording")
                    and seg_queue.empty() and state["status"] != "transcribing"
                    and time.time() - state["last_activity"] > 15
                    and time.time() - state.get("last_hotword_try", 0) > 30
                    and hotwords.has_backlog()):
                state["last_hotword_try"] = time.time()
                threading.Thread(
                    target=hotwords.distill_all,
                    args=(lambda: not state.get("recording") and not state["quit"],),
                    daemon=True).start()

    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=idle_watcher, daemon=True).start()
    reminder.start_watcher(lambda: state["quit"])  # 后台每分钟检查到点提醒，有就开催办

    def on_block(block):
        """每块音频（PortAudio 回调线程，必须轻量）：记录音量给波形。"""
        lv = state["levels"]
        lv.append(float(np.sqrt(np.mean(block ** 2))))
        if len(lv) > 40:
            del lv[:-40]

    def on_segment_cut(seg):
        """切句（话音落+静音确认）回调，PortAudio 线程：标记说完、记话音落时刻并入队。
        提醒模式的攒句停顿从 last_seg_time 算起，不含后续 ASR 识别耗时。"""
        state["speaking"] = False
        state["last_seg_time"] = time.time()
        screen_ctx.release_anchor()  # 说完这句，解锁锚点，空闲期重新跟着前台窗口预热
        if state.get("panel") is not None:
            state["panel"].notify_speech_end()
        seg_queue.put(seg)

    def on_speech_start():
        """一段语音起点：标记正在说话（避免话说一半被判停顿误 flush），顺带刷新活动时间。"""
        state["speaking"] = True
        screen_ctx.set_anchor()  # 记下开口这一刻在哪个窗口，中途切走了后台扫描就跳过
        if state.get("panel") is not None:
            state["panel"].notify_speech_start()
        state["last_activity"] = time.time()

    recorder = Recorder(
        cfg["sample_rate"],
        on_segment=on_segment_cut,
        silence_rms=cfg["silence_rms"],
        silence_seconds=cfg["silence_seconds"],
        min_segment_seconds=cfg["min_segment_seconds"],
        max_segment_seconds=cfg.get("max_segment_seconds", 15.0),
        on_block=on_block,
        on_speech=on_speech_start,
        vad=build_vad(cfg),
        device=cfg.get("input_device") or None,
    )

    def start_recording():
        """按住超过阈值：这时才打开麦克风；模型通常已在启动时加载好。"""
        if state["quit"] or state.get("recording"):
            return
        if state.get("panel_editing"):
            state["warn"] = ("面板编辑中，暂不开始录音。", time.time() + 3)
            return
        state["recording"] = True
        state["overlay_show_at"] = time.time() + overlay_delay  # 延迟露脸，等麦克风真正开始采集
        state["status"] = "awake"
        state["speaking"] = False
        state["last_activity"] = time.time()
        state["levels"] = []
        warm_model_async()  # 正常启动时已加载；这里兜底重试启动加载失败的情况
        try:
            recorder.start()
            print("● 开始录音…")
        except Exception as e:  # noqa: BLE001 麦克风被占用/设备拔出时别拖垮监听线程
            state["recording"] = False
            state["status"] = "idle"
            state["warn"] = (f"麦克风打开失败：{e}", time.time() + 15)
            print(f"[error] 开始录音失败：{e}")

    def stop_recording():
        """松开按键：关闭麦克风，把缓冲里剩下的语音切出来交给 worker。"""
        if not state.get("recording"):
            return
        state["recording"] = False
        try:
            recorder.stop()
        except Exception as e:  # noqa: BLE001
            state["warn"] = (f"麦克风关闭异常：{e}", time.time() + 15)
            print(f"[warn] 停止录音失败：{e}")
        else:
            # recorder.stop() 已把最后一段同步入队；再投结束标记，worker 转写完本轮
            # 全部分段后自动发送。顺序不能反，否则最后一句会落到发送之后。
            seg_queue.put(utterance_end)
        state["speaking"] = False  # 松手即结束本轮说话；没有切出段时也别让悬浮窗停在"正在说话"
        state["status"] = "transcribing" if not seg_queue.empty() else "idle"
        state["last_activity"] = time.time()
        print("■ 停止录音")

    def do_import(path):
        """对给定文件跑导入：进入提醒模式 + 抽字建提醒（在后台线程里跑，别卡监视线程）。
        文件由主界面「导入」tab 选好后经触发文件传来（GUI 子进程不碰模型）。"""
        if state["mode"] != "reminder":
            reminder.clear()  # 从听写切入，作为一次全新提醒对话
            state["mode"] = "reminder"
        state["status"] = "awake"
        state["last_activity"] = time.time()
        print(f"✓ 导入文件，进入提醒模式…{path}")
        reminder.import_file(path)

    def import_trigger_watcher():
        """监视主界面写来的导入触发文件：出现即读路径、删文件、后台跑导入。"""
        trigger = Path(state["import_trigger"])
        trigger.unlink(missing_ok=True)  # 清掉可能残留的旧触发，免得一启动就误导入
        while not state["quit"]:
            try:
                if trigger.exists():
                    path = trigger.read_text(encoding="utf-8").strip()
                    trigger.unlink(missing_ok=True)
                    if path:
                        threading.Thread(target=lambda p=path: do_import(p), daemon=True).start()
            except Exception as e:  # noqa: BLE001 监视线程别被单次异常杀死
                print(f"[warn] 导入触发处理出错：{e}")
            time.sleep(0.5)
    threading.Thread(target=import_trigger_watcher, daemon=True).start()

    def restart_trigger_watcher():
        """监视设置窗口写来的重启触发文件：出现即拉起新进程接班、本进程退出。"""
        trigger = Path(state["restart_trigger"])
        trigger.unlink(missing_ok=True)  # 清掉可能残留的旧触发，免得一启动就误重启
        while not state["quit"]:
            try:
                if trigger.exists():
                    trigger.unlink(missing_ok=True)
                    print("[info] 设置窗口请求重启，拉起新进程接班…")
                    _close_main_window()  # 关掉可能还开着的主窗口子进程，避免遗留旧页面
                    from saymore.proc import spawn_backend
                    spawn_backend()
                    state["quit"] = True
            except Exception as e:  # noqa: BLE001 监视线程别被单次异常杀死
                print(f"[warn] 重启触发处理出错：{e}")
            time.sleep(0.5)
    threading.Thread(target=restart_trigger_watcher, daemon=True).start()

    # 只监听按键，不打开麦克风；真正录音在 start_recording() 里按需开流。
    ptt = PushToTalk(ptt_key, ptt_hold, start_recording, stop_recording)
    try:
        ptt.start()
    except Exception as e:  # noqa: BLE001 键盘钩子被安全软件限制时至少让程序继续跑
        state["warn"] = (f"按键监听启动失败：{e}", time.time() + 30)
        print(f"[error] 按住说话按键监听启动失败：{e}")

    ready_marker.write_text("1", encoding="utf-8")  # 后台已就绪：悬浮窗/主界面的"初始化中"提示消失
    state["backend_ready"] = True

    try:
        if overlay_thread is not None:
            overlay_thread.join()  # 悬浮窗已在前面拉起独立线程跑，这里只是等它退出（用户点"退出程序"）
        else:
            keyboard.wait()
    except KeyboardInterrupt:
        print("\n退出。")
    finally:
        ptt.stop()


if __name__ == "__main__":
    main()
