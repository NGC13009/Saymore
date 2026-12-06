# -*- coding: utf-8 -*-
"""配置：DEFAULT_CONFIG 种子 + config.json 读写。

DEFAULT_CONFIG 是"种子"。load_config() 启动时把缺失项补写回 config.json，让
config.json 成为完整的单一配置真源——设置窗口直接读它即所见即所得。用户改过
的键原样保留，只补没有的。"""
import json
import re

import saymore.ui.style as ui_style
from saymore.paths import CONFIG_PATH, _resolve


CONFIG_VERSION = 4

DEFAULT_CONFIG = {
    "config_version": CONFIG_VERSION,  # 配置结构版本；load_config 据此做一次性默认值迁移
    "autostart": False,       # 登录 Windows 时是否自动后台启动 Saymore（走任务计划程序，见 saymore/win/autostart.py）
    "ptt_key": "caps lock",   # 按住说话按键（caps lock / right alt / f8 / ctrl+space…）；只读监听，不注册系统热键
    "ptt_hold_seconds": 0.3,  # 按住超过此秒数才打开麦克风开始录音；不足阈值直接忽略
    "llama_server_exe": "llama-cpp/llama-server.exe",  # llama.cpp 预编译 Vulkan 版 llama-server 路径
    "gguf_model": "models/Qwen3-ASR-1.7B-GGUF/Qwen3-ASR-1.7B-IQ4_NL.gguf",       # qwen_gguf: 主模型(LLM 解码器)。IQ4_NL(NormalFloat4)与训练 QLoRA nf4 码本对齐,训推一致
    "gguf_mmproj": "models/Qwen3-ASR-1.7B-GGUF/mmproj-Qwen3-ASR-1.7B-Q8_0.gguf", # qwen_gguf: 音频编码器
    "llama_port": 8901,          # qwen_gguf: llama-server 本地端口
    "asr_min_confidence": 0.6,   # 置信度(生成 token 平均概率 0..1)低于此值视为没听清，提示后丢弃不上屏；0=不启用
    "asr_zh_en_only": True,      # 只说中英文：丢弃误识别成日文假名/韩文的整句（绝不粘出日韩文）
    "language": "Chinese",       # 识别语言（Qwen 用英文语言名；留空/None=自动检测）
    "device": "auto",            # auto=启动时探测 vulkan-1.dll，有则用 GPU，无则回退 CPU；也可显式填 cuda / cpu
    "sample_rate": 16000,        # 输入采样率（Qwen3-ASR 内部按 16kHz 处理）
    "input_device": "",          # 麦克风：""=系统默认；否则填 sounddevice 里的设备名
    "vad_model": "silero_vad.onnx",  # Silero VAD v5 模型路径（相对脚本目录或绝对）。存在则用 sherpa-onnx VoiceActivityDetector 高级接口切句
    "vad_threshold": 0.25,       # Silero VAD 概率阈值：>此值视为人声。官方默认 0.5；0.25 偏远讲/轻声
    "silence_rms": 0.004,        # 回退方案：VAD 模型缺失时用的 RMS 静音阈值（float32 振幅），低于此视为静音
    "silence_seconds": 0.5,      # 连续静音超过此时长即切一句，丢给后台转写
    "min_segment_seconds": 0.15, # 一句短于此时长视为误触/碎句，丢弃
    "max_segment_seconds": 15.0, # 一句超过此时长即强制切句
    "min_speech_peak": 0.02,     # 整段峰值低于此值判为背景噪音；保留极低底噪过滤，同时接收远麦
    "paste": True,               # True=自动粘贴; False=仅复制到剪贴板
    "simplified": True,          # True=用 OpenCC 把繁体统一转成简体
    "local_polish": True,        # True=允许使用本地整理模型（手动整理也依赖它）：走 llama-server+整理 LoRA
    "auto_polish": True,         # True=每次发送前先按 polish_mode 整理；False=直接发送识别原文，手动整理仍可用
    "auto_send": True,           # True=松开按键说完后自动发送到光标处；False=只攒在面板，等发送指令词/标题栏按钮
    "polish_mode": "小范围整理",  # 默认整理模式：小范围整理/深度整理/邮件整理/00后整理
    "polish_quiet_seconds": 10.0,   # 兼容旧配置，已停用自动整理计时
    "polish_min_confidence": 0.6,   # 整理置信度低于此值：面板里该段标红提示用户复核，不丢弃/不阻断回填
    "panel_low_conf_rgb": ui_style.PANEL_LOW_CONF_RGB,  # 整理置信度偏低：红色
    "save_audio": False,         # 默认关闭；True=留存语音 wav+转写结果给端到端微调攒同分布数据
    "log_input_text": True,      # True=日志保留识别/整理的原文；False=日志里出现用户输入的位置统一显示 *
    "panel": True,               # True=识别句先进右下角半透明玻璃面板缓冲，可语音纠正后再整理回填输入框
    # 磨砂面板外观：默认值统一取自 ui_style 主题，配置可覆盖
    "panel_tint": ui_style.PANEL_TINT,
    "panel_text_rgb": ui_style.PANEL_TEXT_RGB,             # 已整理：绿色
    "panel_raw_text_rgb": ui_style.PANEL_RAW_TEXT_RGB,     # 未整理：黑色
    "panel_hint_text_rgb": ui_style.PANEL_HINT_TEXT_RGB,   # 状态提示：最淡
    "panel_font_px": None,      # None=跟随 Windows 默认 UI 字体；数值=逻辑像素并按当前显示器 DPI 换算
    "panel_max_h": 240,
    "overlay": True,             # True=屏幕显示录音状态小圆点
    "overlay_size_px": 48,       # 圆环标准逻辑直径；实际像素随当前显示器 DPI 自动换算
    "overlay_always_visible": False,  # False=只在语音输入/加载/下载/主界面打开时显示；True=常驻显示猫猫球
    "overlay_delay_seconds": 0.3,     # 录音开始后延迟多久才弹出悬浮窗：等麦克风真正开始采集再露面，避免用户照提示开口却漏掉首字
    "capsule_offset": None,      # 小圆拖动锚点；None 默认工作区右下角，卡片按周围空间展开
    "overlay_offset": None,      # 小圆窗距主屏工作区右下角 [右,下]；拖动后记住，换分辨率仍对齐
    "main_window_warm": True,    # 主界面关窗后只隐藏、进程常驻，下次打开免 WebView2 冷启动（约多占 130MB 私有内存）
    "main_window_prewarm": True, # 后端就绪后后台预热隐藏主界面，让开机后第一次打开也快
    # 无云端 LLM 配置：转写/四种整理/屏幕提词/历史热词全部走本地 llama-server + 多 LoRA
    "qwen_context_file": "terms.txt",
    "bias_max_terms": 150,       # 偏置词表总上限（含命令词）；优先级：命令词>屏幕热词>静态术语>历史热词
    "screen_bias_max_terms": 20, # 屏幕热词份额硬上限
    "static_bias_max_terms": 15, # 静态术语份额硬上限；历史热词无 cap，吃剩余
    "focus_window_title": "",    # 留空=通用：一律在当前前台窗口自动找输入框
    "focus_input_name": "",      # 仅当前台命中 focus_window_title 时才用 UIA 精确定位到此名字的输入控件
    # 指令词默认全空：是否启用某一类指令由用户在设置里自行添加，程序不预置任何词
    "send_words": [],        # 整句只说这些词之一时，不打字而是切回窗口回填/回车提交
    "auto_enter": False,     # 发送时是否自动按回车提交
    "confirm_words": [],
    "undo_words": [],
    "clear_words": [],
    "polish_words": [],
    "quit_words": [],
    "reminders_file": "reminders.json",  # 提醒数据存储路径（相对 _resolve）
    "reminder_to_dictation_words": [],
}

SENTENCE_END = "。！？.!?…~"     # 已以这些标点结尾则不再补句号

# 日文假名 + 韩文谚文（含 Jamo）。只说中英文时，命中即视为误识别整句丢弃
JA_KO_RE = re.compile(r"[぀-ヿ가-힣ᄀ-ᇿ㄰-㆏]")


def _as_version(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 1


def _normalize_key(value):
    return " ".join(str(value or "").strip().lower().split())


def _migrate(cfg, on_disk):
    """一次性迁移旧版默认值。只改仍是旧默认的项，用户显式设置过的保留。"""
    version = _as_version(on_disk.get("config_version", 1))
    if version >= CONFIG_VERSION:
        return
    if version < 2 and _normalize_key(on_disk.get("ptt_key")) == "right alt":
        cfg["ptt_key"] = DEFAULT_CONFIG["ptt_key"]
    # v3: 早期版本默认 auto_enter=True，导致每句输入后都会多按一次回车；新默认改成 False。
    # 旧配置里仍是 True 的视为沿用旧默认，一次性关掉；需要回车可在设置里重新打开。
    if version < 3 and cfg.get("auto_enter") is True:
        cfg["auto_enter"] = False
    # v4: 语音留存默认从开启改为关闭。该键此前未在设置界面暴露，旧配置里的 True
    # 都是旧默认自动补的，一次性关掉；之后用户主动开启的值不受影响。
    if version < 4 and cfg.get("save_audio") is True:
        cfg["save_audio"] = False
    cfg["config_version"] = CONFIG_VERSION


def load_config():
    """DEFAULT_CONFIG 是"种子"：首次或新增项时给默认值。启动即把缺失项补写进
    config.json，让它成为完整的单一配置真源。用户改过的键原样保留（cfg.update
    覆盖在后），只补没有的；旧版默认值按 CONFIG_VERSION 做一次性迁移。"""
    cfg = dict(DEFAULT_CONFIG)
    on_disk = {}
    if CONFIG_PATH.exists():
        try:
            on_disk = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            cfg.update(on_disk)
        except Exception as e:
            print(f"[warn] 读取 config.json 失败，使用默认配置: {e}")
            return cfg  # 文件坏了别拿默认覆盖它，留着让用户/power user 自己修
    if on_disk:
        _migrate(cfg, on_disk)
    if cfg != on_disk:  # 有缺失的默认项/迁移项 → 补写回盘（用户值已在 cfg 里保留）
        CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg
