"""设置面板：语音留存开关必须出现在界面里，并能真正写回 config。

保存后由后端重启生效；这里只验证界面数据与 config.json 的往返。
"""
import json
import tempfile
import unittest
from pathlib import Path

from saymore.config import DEFAULT_CONFIG
from saymore.ui import settings


def _field(cfg, key):
    data = settings.settings_data(cfg, Path("."))
    for cat in data["settings"]:
        for f in cat["fields"]:
            if f["key"] == key:
                return f
    return None


class SaveAudioToggleTest(unittest.TestCase):
    def test_default_is_off(self):
        """默认不写盘；需要留存训练数据时由用户在设置里主动开启。"""
        self.assertFalse(DEFAULT_CONFIG["save_audio"])

    def test_exposed_as_bool_reflecting_config(self):
        """设置界面必须渲染出这个开关，且值来自 config。"""
        for value in (True, False):
            field = _field({"save_audio": value}, "save_audio")
            self.assertIsNotNone(field)
            self.assertEqual(field["type"], "bool")
            self.assertEqual(field["value"], value)

    def test_save_persists_toggle(self):
        """关掉后写回 config.json，其他键原样保留。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            config_path.write_text(json.dumps({"ptt_key": "f8", "save_audio": True}),
                                   encoding="utf-8")
            settings.save(config_path, {"save_audio": False})
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertFalse(saved["save_audio"])
            self.assertEqual(saved["ptt_key"], "f8")

            settings.save(config_path, {"save_audio": True})
            self.assertTrue(json.loads(config_path.read_text(encoding="utf-8"))["save_audio"])


class LogInputTextToggleTest(unittest.TestCase):
    def test_default_is_on(self):
        """默认和旧版一样，把识别原文写进日志，便于排查问题。"""
        self.assertTrue(DEFAULT_CONFIG["log_input_text"])

    def test_exposed_as_bool_reflecting_config(self):
        """设置界面必须渲染出日志记录输入文本开关，且值来自 config。"""
        for value in (True, False):
            field = _field({"log_input_text": value}, "log_input_text")
            self.assertIsNotNone(field)
            self.assertEqual(field["type"], "bool")
            self.assertEqual(field["value"], value)

    def test_save_persists_toggle(self):
        """关闭后写回 config.json，其他键原样保留。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            config_path.write_text(json.dumps({"ptt_key": "f8", "log_input_text": True}),
                                   encoding="utf-8")
            settings.save(config_path, {"log_input_text": False})
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertFalse(saved["log_input_text"])
            self.assertEqual(saved["ptt_key"], "f8")

            settings.save(config_path, {"log_input_text": True})
            self.assertTrue(json.loads(config_path.read_text(encoding="utf-8"))["log_input_text"])


class AutoSendToggleTest(unittest.TestCase):
    def test_default_is_on(self):
        """默认松手自动发送到光标，保持按住说话的自动化体验。"""
        self.assertTrue(DEFAULT_CONFIG["auto_send"])

    def test_exposed_as_bool_reflecting_config(self):
        """设置界面必须渲染出自动发送开关，且值来自 config。"""
        for value in (True, False):
            field = _field({"auto_send": value}, "auto_send")
            self.assertIsNotNone(field)
            self.assertEqual(field["type"], "bool")
            self.assertEqual(field["value"], value)

    def test_save_persists_toggle(self):
        """关掉后写回 config.json，其他键原样保留。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            config_path.write_text(json.dumps({"ptt_key": "f8", "auto_send": True}),
                                   encoding="utf-8")
            settings.save(config_path, {"auto_send": False})
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertFalse(saved["auto_send"])
            self.assertEqual(saved["ptt_key"], "f8")


if __name__ == "__main__":
    unittest.main()
