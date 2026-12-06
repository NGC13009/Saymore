"""主界面跨进程定位与唤醒：pid 文件、显示触发文件、命名事件、进程存活判定。"""
import ctypes
import os
import tempfile
import unittest
from pathlib import Path

from saymore.win.ui_window import (clear_pid, consume_show_request, create_show_event,
                                   find_window, focus_existing, is_open, pid_path,
                                   process_alive, read_pid, show_event_name,
                                   show_trigger_path, signal_show, ui_tag,
                                   wait_show_event, write_pid)


class UiWindowPidTest(unittest.TestCase):
    def test_missing_pid_file_reads_zero(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "config.json"
            self.assertEqual(read_pid(cfg), 0)
            self.assertFalse(is_open(cfg))
            self.assertFalse(focus_existing(cfg))

    def test_broken_pid_file_reads_zero(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "config.json"
            pid_path(cfg).write_text("not-a-pid", encoding="utf-8")
            self.assertEqual(read_pid(cfg), 0)

    def test_pid_roundtrip_and_clear_only_own(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "config.json"
            write_pid(cfg)
            self.assertEqual(read_pid(cfg), os.getpid())
            pid_path(cfg).write_text("12345", encoding="utf-8")
            clear_pid(cfg)  # 不是自己写的，不能删
            self.assertTrue(pid_path(cfg).exists())
            pid_path(cfg).unlink()
            write_pid(cfg)
            clear_pid(cfg)
            self.assertFalse(pid_path(cfg).exists())

    def test_invalid_process_has_no_window(self):
        """2147483647 不是合法 Windows PID，不能误找到一个窗口。"""
        self.assertEqual(find_window(0), 0)
        self.assertEqual(find_window(2 ** 31 - 1), 0)

    def test_stale_pid_pointing_at_missing_process_is_not_open(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "config.json"
            pid_path(cfg).write_text(str(2 ** 31 - 1), encoding="utf-8")
            self.assertFalse(is_open(cfg))
            self.assertFalse(focus_existing(cfg))


class UiWindowShowRequestTest(unittest.TestCase):
    def test_tag_stable_per_directory_and_distinct(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            ca, cb = Path(a) / "config.json", Path(b) / "config.json"
            self.assertEqual(ui_tag(ca), ui_tag(ca))
            self.assertNotEqual(ui_tag(ca), ui_tag(cb))
            self.assertEqual(show_event_name(ca), f"Local\\Saymore.MainWindow.Show.{ui_tag(ca)}")

    def test_signal_without_event_still_writes_request(self):
        """UI 进程还在启动、事件还没建好时，请求必须留在触发文件里等它轮询到。"""
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "config.json"
            self.assertFalse(signal_show(cfg, "runtime"))
            self.assertEqual(show_trigger_path(cfg).read_text(encoding="utf-8"), "runtime")
            self.assertEqual(consume_show_request(cfg), "runtime")
            self.assertIsNone(consume_show_request(cfg))

    @unittest.skipUnless(os.name == "nt", "Windows 命名事件")
    def test_event_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "config.json"
            h = create_show_event(cfg)
            self.assertIsNotNone(h)
            try:
                self.assertFalse(wait_show_event(h, 0))  # 自动重置，初始无信号
                self.assertTrue(signal_show(cfg, "runtime"))
                self.assertTrue(wait_show_event(h, 0))
                self.assertFalse(wait_show_event(h, 0))  # 消费后自动复位
                self.assertEqual(consume_show_request(cfg), "runtime")
            finally:
                if h:
                    k = ctypes.windll.kernel32
                    k.CloseHandle.argtypes = [ctypes.c_void_p]
                    k.CloseHandle(h)

    @unittest.skipUnless(os.name == "nt", "Windows 进程查询")
    def test_process_alive(self):
        self.assertTrue(process_alive(os.getpid()))
        self.assertFalse(process_alive(0))
        self.assertFalse(process_alive(2 ** 31 - 1))


if __name__ == "__main__":
    unittest.main()
