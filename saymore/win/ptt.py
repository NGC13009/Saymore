# -*- coding: utf-8 -*-
"""按住说话（Push-to-Talk）的全局按键监听。

只轮询按键状态，不注册系统热键、不拦截按键事件，因此与其他软件的快捷键没有
抢占关系：冲突时本程序始终最后响应，对方的行为不受影响。

用法：构造时给按键、长按阈值和起止回调，start() 起守护线程，stop() 退出。
只有按住超过阈值才会回调 on_start；松开或退出时回调 on_stop。按下后不足阈值
就松开，不会触发任何回调，也就不会打开麦克风。

Caps Lock 是切换键：长按录音会把它切换一次，因此松开（或退出时仍在录音）会
再补一次 Caps Lock，把大小写锁定状态还原；不足阈值的短按不还，保留正常切换。
"""
import os
import threading
import time

import keyboard

# 裸的左右修饰键直接用 Win32 物理键状态查，避免只依赖键盘钩子的上报差异
# （Windows 常把右 Alt 报成 AltGr，keyboard 库的 is_pressed 对该键名并不稳）。
# caps lock 也走物理键查询，键盘钩子对切换键的上报并不可靠。
_SIDED_VK = {
    "left alt": 0xA4, "right alt": 0xA5, "alt gr": 0xA5,
    "left ctrl": 0xA2, "right ctrl": 0xA3,
    "left shift": 0xA0, "right shift": 0xA1,
    "caps lock": 0x14,
}

# right alt 在 Windows 上常被发送为 AltGr（scan 541）；同时也保留 "right alt"
# 这个写法，兼容只上报右 Alt 的键盘/远程桌面。
_KEY_ALIASES = {
    "right alt": ("alt gr", "right alt"),
    "rightalt": ("alt gr", "right alt"),
    "right_alt": ("alt gr", "right alt"),
    "ralt": ("alt gr", "right alt"),
    "capslock": ("caps lock",),
    "caps_lock": ("caps lock",),
}
# 这些是高频冲突/会触发菜单或输入法切换的裸修饰键：启动时值得提醒用户。
_HIGH_CONFLICT_KEYS = {"alt", "left alt", "right alt", "alt gr",
                       "ctrl", "left ctrl", "right ctrl",
                       "shift", "left shift", "right shift",
                       "windows", "left windows", "right windows"}


def _normalize_spaces(text):
    return " ".join(str(text or "").strip().lower().split())


def key_checks(spec):
    """把配置里的按键写法转成 keyboard.is_pressed 可查询的键名列表。
    right alt 会同时查 AltGr 和右 Alt 两种上报方式。"""
    name = _normalize_spaces(spec)
    if not name:
        raise ValueError("按键不能为空")
    checks = _KEY_ALIASES.get(name)
    if checks:
        return list(checks)
    return [name]


def validate_key(spec):
    """校验按键写法，返回去掉首尾空白的原始文本供日志/界面显示。"""
    for check in key_checks(spec):
        try:
            steps = keyboard.parse_hotkey(check)
        except Exception as exc:  # noqa: BLE001 keyboard 内部解析异常类型不固定
            raise ValueError(f"无法识别的按键 {spec!r}：{exc}") from exc
        if len(steps) != 1:
            raise ValueError("只支持单个同时按下的组合键，不支持逗号分隔的多步按键")
    return str(spec).strip()


def is_high_conflict_key(spec):
    """裸修饰键（Alt/Ctrl/Shift/Win）很容易和系统或其他软件冲突。"""
    return _normalize_spaces(spec) in _HIGH_CONFLICT_KEYS


def is_caps_lock_key(spec):
    """配置里写的按键是否解析为 Caps Lock（含 capslock / caps_lock 别名）。"""
    return "caps lock" in key_checks(spec)


def _toggle_caps_lock():
    """模拟按一次 Caps Lock，把长按录音期间切过去的状态还原。"""
    if os.name != "nt":
        return
    import ctypes
    u = ctypes.windll.user32
    u.keybd_event(0x14, 0, 0, 0)       # VK_CAPITAL 按下（切换在按下时发生）
    u.keybd_event(0x14, 0, 0x0002, 0)  # KEYEVENTF_KEYUP


class PushToTalk:
    """轮询式长按监听器。

    poll(now) 是纯函数式的状态推进，抽出来便于单元测试；后台线程只负责定时调用它。
    """

    def __init__(self, key, hold_seconds, on_start, on_stop,
                 is_down=None, toggle_caps=None, poll_interval=0.02, clock=time.monotonic):
        self.key = validate_key(key)
        self.hold_seconds = max(0.0, float(hold_seconds))
        self.on_start = on_start
        self.on_stop = on_stop
        self._checks = key_checks(self.key)
        self._vk = next((_SIDED_VK[c] for c in self._checks if c in _SIDED_VK), None)
        self._is_caps = "caps lock" in self._checks
        self._toggle_caps = toggle_caps or _toggle_caps_lock
        self._is_down = is_down or self._read_keyboard
        self.poll_interval = max(0.005, float(poll_interval))
        self._clock = clock
        self._thread = None
        self._stop = threading.Event()
        self._down = False
        self._active = False
        self._pressed_at = 0.0
        self._caps_dirty = False  # 本轮长按录音切过一次 Caps Lock，松开要还原

    def _read_keyboard(self):
        if self._vk is not None and os.name == "nt":
            # 直接查物理键状态，区分左右修饰键；也避开 alt gr / right alt 的上报名差异。
            try:
                import ctypes
                return bool(ctypes.windll.user32.GetAsyncKeyState(self._vk) & 0x8000)
            except Exception:  # noqa: BLE001 查询失败时退回键盘钩子
                pass
        return any(keyboard.is_pressed(check) for check in self._checks)

    @property
    def active(self):
        """当前是否已经越过阈值、处于“正在录音”态。"""
        return self._active

    def poll(self, now):
        """推进一次按键状态。now 用单调时钟，单位秒。"""
        down = bool(self._is_down())
        if down:
            if not self._down:
                self._down = True
                self._pressed_at = now
            elif not self._active and now - self._pressed_at >= self.hold_seconds:
                self._active = True
                self._caps_dirty = self._is_caps
                self._safe_call(self.on_start)
        elif self._down:
            self._down = False
            if self._active:
                self._active = False
                self._restore_caps()
                self._safe_call(self.on_stop)

    def _restore_caps(self):
        """长按录音结束后把 Caps Lock 切回按下前的状态；短按不调用。"""
        if not self._caps_dirty:
            return
        self._caps_dirty = False
        try:
            self._toggle_caps()
        except Exception as exc:  # noqa: BLE001 恢复失败不能杀死监听线程
            print(f"[warn] 恢复 Caps Lock 状态失败：{exc}")

    def _safe_call(self, fn):
        if fn is None:
            return
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 回调异常不能杀死监听线程
            print(f"[warn] 按住说话回调失败：{exc}")

    def _run(self):
        while not self._stop.is_set():
            self.poll(self._clock())
            self._stop.wait(self.poll_interval)

    def start(self):
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="saymore-push-to-talk")
        self._thread.start()

    def stop(self):
        """停止监听；若正处于录音态，补一次 on_stop，保证麦克风被关掉。"""
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.0)
        self._thread = None
        if self._active:
            self._active = False
            self._down = False
            self._restore_caps()
            self._safe_call(self.on_stop)
