"""没有 tkinter 时，右键菜单和确认框必须退回原生 Win32 实现而不是直接报错。"""
import sys
import unittest
from unittest.mock import patch

import saymore.ui.style as style


class TkinterFallbackTest(unittest.TestCase):
    def test_popup_menu_falls_back_to_native(self):
        with patch.dict(sys.modules, {"tkinter": None}), \
                patch.object(style, "_popup_menu_win32") as native:
            style.popup_menu([("主界面", lambda: None)])
            native.assert_called_once()

    def test_confirm_falls_back_to_message_box(self):
        with patch.dict(sys.modules, {"tkinter": None}), \
                patch.object(style, "_confirm_win32", return_value=True) as native:
            self.assertTrue(style.confirm("退出确认", "确认退出？"))
            native.assert_called_once_with("退出确认", "确认退出？")


if __name__ == "__main__":
    unittest.main()
