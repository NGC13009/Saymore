# -*- coding: utf-8 -*-
"""主界面窗口的跨进程定位与唤醒。

主界面是独立子进程，语音后端/悬浮窗只能通过约定好的文件找到它：
- `.ui_main.pid`：UI 进程启动后立刻写入自己的 pid，其它进程按 pid 枚举该进程的窗口。
  不要用窗口标题判断——外部程序完全可能碰巧同名（例如 VS Code 打开 Saymore 目录时，
  窗口标题就正好是 "Saymore"）。
- `.ui_main_show` + 命名事件：主界面关窗后只隐藏不退出，后端点托盘时写触发文件里的
  tab 名并 SetEvent，UI 进程监听线程收到后重建页面、显示窗口。

`is_open()` 仍只认"可见窗口"：隐藏的常驻窗口不算打开，悬浮猫据此决定是否露脸。
"""
import ctypes
import hashlib
import os
import time
from ctypes import wintypes
from pathlib import Path

PID_FILE = ".ui_main.pid"
SHOW_FILE = ".ui_main_show"
_STILL_ACTIVE = 259
_SHOW_EVENT_PREFIX = "Saymore.MainWindow.Show"


def pid_path(config_path):
    return Path(config_path).parent / PID_FILE


def write_pid(config_path):
    """UI 进程写自己的 pid；窗口还没真正显示前也可以写，find_window 会返回 0。"""
    pid_path(config_path).write_text(str(os.getpid()), encoding="utf-8")


def clear_pid(config_path):
    """删 pid 文件；只删自己写的那个，避免误删新实例留下的记录。"""
    p = pid_path(config_path)
    try:
        if p.read_text(encoding="utf-8").strip() == str(os.getpid()):
            p.unlink(missing_ok=True)
    except OSError:
        pass


def read_pid(config_path):
    try:
        return int(pid_path(config_path).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0


def ui_tag(config_path):
    """按配置目录生成实例标识；开发版/打包版/不同用户目录各自独立。
    不能用内置 hash()：PYTHONHASHSEED 随机，两个子进程会得出不同值。"""
    return hashlib.md5(str(Path(config_path).parent).encode("utf-8")).hexdigest()[:12]


def show_event_name(config_path):
    return f"Local\\{_SHOW_EVENT_PREFIX}.{ui_tag(config_path)}"


def show_trigger_path(config_path):
    return Path(config_path).parent / SHOW_FILE


def process_alive(pid):
    """pid 对应进程是否还活着。0/非法 pid 一律 False。"""
    if not pid or os.name != "nt":
        return False
    try:
        k = ctypes.windll.kernel32
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        h = k.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = wintypes.DWORD()
            ok = k.GetExitCodeProcess(h, ctypes.byref(code))
            return bool(ok) and code.value == _STILL_ACTIVE
        finally:
            k.CloseHandle(h)
    except Exception:
        return False


def ui_process_alive(config_path):
    return process_alive(read_pid(config_path))


def create_show_event(config_path):
    """UI 进程创建自动重置命名事件，返回句柄（进程生命周期内必须挂着）。
    非 Windows 或建失败返回 None，显示请求退化为轮询触发文件。"""
    if os.name != "nt":
        return None
    try:
        k = ctypes.windll.kernel32
        k.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL,
                                   wintypes.BOOL, wintypes.LPCWSTR]
        k.CreateEventW.restype = wintypes.HANDLE
        h = k.CreateEventW(None, False, False, show_event_name(config_path))
        return h or None
    except Exception:
        return None


def wait_show_event(handle, timeout_ms):
    """等一次显示信号。没有事件句柄时退化为 sleep，避免调用方空转。"""
    if not handle:
        time.sleep(max(0, min(timeout_ms, 1000)) / 1000)
        return False
    try:
        k = ctypes.windll.kernel32
        k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k.WaitForSingleObject.restype = wintypes.DWORD
        return k.WaitForSingleObject(handle, int(timeout_ms)) == 0
    except Exception:
        time.sleep(max(0, min(timeout_ms, 1000)) / 1000)
        return False


def signal_show(config_path, tab="settings"):
    """写触发文件（tab）并 SetEvent 唤醒 UI 进程。
    返回事件是否成功唤起；进程可能仍在启动，此时监听线程会轮询到触发文件。"""
    try:
        show_trigger_path(config_path).write_text(str(tab or "settings"), encoding="utf-8")
    except OSError:
        return False
    if os.name != "nt":
        return False
    try:
        k = ctypes.windll.kernel32
        k.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        k.OpenEventW.restype = wintypes.HANDLE
        h = k.OpenEventW(0x0002, False, show_event_name(config_path))  # EVENT_MODIFY_STATE
        if not h:
            return False
        try:
            k.SetEvent(h)
        finally:
            k.CloseHandle(h)
        return True
    except Exception:
        return False


def consume_show_request(config_path):
    """读走并删除显示请求；没有返回 None。"""
    p = show_trigger_path(config_path)
    try:
        tab = p.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    p.unlink(missing_ok=True)
    return tab or "settings"


def find_window(pid):
    """返回该进程第一个可见顶层窗口句柄；没有则返回 0。"""
    if os.name != "nt" or not pid:
        return 0
    try:
        u = ctypes.windll.user32
        wndenumproc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.IsWindowVisible.restype = wintypes.BOOL
        found = []

        @wndenumproc
        def _cb(hwnd, _lp):
            wpid = wintypes.DWORD()
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
            if wpid.value == pid and u.IsWindowVisible(hwnd):
                found.append(hwnd)
                return False  # 找到第一个就停
            return True

        u.EnumWindows(_cb, 0)
        return found[0] if found else 0
    except Exception:
        return 0


def focus_window(hwnd):
    """复原并前置窗口。用 topmost 脉冲绕过 Windows 抢焦点保护（同旧实现）。"""
    if not hwnd:
        return False
    try:
        u = ctypes.windll.user32
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.ShowWindow(hwnd, 9)      # SW_RESTORE：最小化过就复原
        u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
        u.SetWindowPos(hwnd, wintypes.HWND(-1), 0, 0, 0, 0, 0x13)  # HWND_TOPMOST
        u.SetWindowPos(hwnd, wintypes.HWND(-2), 0, 0, 0, 0, 0x13)  # HWND_NOTOPMOST
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        u.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def is_open(config_path):
    """主界面是否正在显示（有可见顶层窗口）。隐藏的常驻窗口不算打开。"""
    return bool(find_window(read_pid(config_path)))


def focus_existing(config_path):
    """已有可见主界面就复原+前置并返回 True；没开返回 False。"""
    hwnd = find_window(read_pid(config_path))
    if not hwnd:
        return False
    return focus_window(hwnd)


def show_existing(config_path, tab="settings"):
    """复用已有主界面：可见→前置；进程活着但隐藏→发信号让它重建并显示。
    进程不存在返回 False，由调用方冷启动。"""
    pid = read_pid(config_path)
    if not process_alive(pid):
        return False
    if focus_existing(config_path):
        return True
    signal_show(config_path, tab)
    return True


def focus_when_visible(config_path, timeout_s=3.0, interval_s=0.025):
    """等窗口真正可见后再前置。由后端在发显示信号后调用——它刚从托盘收到点击，
    比 UI 子进程更有资格抢前台，topmost 脉冲才压得住其它窗口。"""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if focus_existing(config_path):
            return True
        time.sleep(interval_s)
    return False


def focus_existing_wait(config_path, timeout_s=5.0, tab="settings"):
    """轮询等已有主窗现身并前置：给"另一实例正在建窗但还没显示"的场景兜底。
    目标进程如果只是隐藏着（常驻窗口），发信号唤醒它，别干等到超时。"""
    deadline = time.monotonic() + timeout_s
    signaled = False
    while time.monotonic() < deadline:
        if focus_existing(config_path):
            return True
        if not signaled and ui_process_alive(config_path):
            signal_show(config_path, tab)
            signaled = True
        time.sleep(0.1)
    return False
