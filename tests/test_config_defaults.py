import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from saymore.config import DEFAULT_CONFIG, load_config


class AudioSensitivityDefaultsTest(unittest.TestCase):
    def test_new_install_uses_more_sensitive_audio_defaults(self):
        expected = {
            "vad_threshold": 0.25,
            "silence_rms": 0.004,
            "min_speech_peak": 0.02,
            "asr_min_confidence": 0.6,
        }
        self.assertEqual({key: DEFAULT_CONFIG[key] for key in expected}, expected)

        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            with patch("saymore.config.CONFIG_PATH", config_path):
                self.assertEqual(
                    {key: load_config()[key] for key in expected},
                    expected,
                )
            self.assertTrue(config_path.exists())


class PushToTalkDefaultsTest(unittest.TestCase):
    def test_default_key_and_threshold(self):
        self.assertEqual(DEFAULT_CONFIG["ptt_key"], "caps lock")
        self.assertEqual(DEFAULT_CONFIG["ptt_hold_seconds"], 0.3)
        self.assertTrue(DEFAULT_CONFIG["auto_polish"])


class CommandWordDefaultsTest(unittest.TestCase):
    def test_no_command_words_configured_by_default(self):
        """指令词默认全空：不预置发送/回退/清空/整理/退出等词，用户可自行添加。"""
        keys = ("send_words", "confirm_words", "undo_words", "clear_words",
                "polish_words", "quit_words", "reminder_to_dictation_words")
        self.assertEqual({key: DEFAULT_CONFIG[key] for key in keys}, {key: [] for key in keys})

        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            with patch("saymore.config.CONFIG_PATH", config_path):
                cfg = load_config()
            self.assertEqual({key: cfg[key] for key in keys}, {key: [] for key in keys})


class MainWindowPerformanceDefaultsTest(unittest.TestCase):
    def test_main_window_is_warm_and_prewarmed_by_default(self):
        """主界面默认关窗常驻 + 启动预热，避免每次点托盘都走 WebView2 冷启动。"""
        self.assertTrue(DEFAULT_CONFIG["main_window_warm"])
        self.assertTrue(DEFAULT_CONFIG["main_window_prewarm"])


class ConfigMigrationTest(unittest.TestCase):
    def _load(self, payload):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            config_path.write_text(json.dumps(payload), encoding="utf-8")
            with patch("saymore.config.CONFIG_PATH", config_path):
                cfg = load_config()
            return cfg, json.loads(config_path.read_text(encoding="utf-8"))

    def test_old_default_right_alt_migrates_to_caps_lock(self):
        """旧版默认 right alt 升级后一次性改成 caps lock，并写入版本号。"""
        cfg, saved = self._load({"ptt_key": "right alt"})
        self.assertEqual(cfg["ptt_key"], "caps lock")
        self.assertEqual(saved["ptt_key"], "caps lock")
        self.assertEqual(saved["config_version"], 4)

    def test_explicit_non_default_key_is_kept(self):
        """用户显式设置过的按键不在迁移范围里。"""
        cfg, saved = self._load({"ptt_key": "f8", "config_version": 1})
        self.assertEqual(cfg["ptt_key"], "f8")
        self.assertEqual(saved["ptt_key"], "f8")
        self.assertEqual(saved["config_version"], 4)

    def test_migrated_key_is_not_overwritten_on_next_load(self):
        """迁移只做一次：之后用户手动改回 right alt 不会被反复覆盖。"""
        cfg, saved = self._load({"ptt_key": "right alt", "config_version": 2})
        self.assertEqual(cfg["ptt_key"], "right alt")
        self.assertEqual(saved["config_version"], 4)

    def test_old_default_auto_enter_migrates_off(self):
        """早期版本默认每句后按回车；升级后一次性关闭，避免句子被自动提交/换行。"""
        cfg, saved = self._load({"auto_enter": True})
        self.assertFalse(cfg["auto_enter"])
        self.assertFalse(saved["auto_enter"])
        self.assertEqual(saved["config_version"], 4)

    def test_explicit_auto_enter_is_kept_in_current_version(self):
        """当前版本里用户主动打开的自动回车不再被迁移覆盖。"""
        cfg, saved = self._load({"auto_enter": True, "config_version": 4})
        self.assertTrue(cfg["auto_enter"])
        self.assertTrue(saved["auto_enter"])

    def test_old_default_save_audio_migrates_off(self):
        """旧配置里自动补的 save_audio=True 属于旧默认，升级后一次性改成关闭。"""
        cfg, saved = self._load({"save_audio": True})
        self.assertFalse(cfg["save_audio"])
        self.assertFalse(saved["save_audio"])
        self.assertEqual(saved["config_version"], 4)

    def test_explicit_save_audio_is_kept_in_current_version(self):
        """当前版本里用户主动开启的语音留存不再被迁移覆盖。"""
        cfg, saved = self._load({"save_audio": True, "config_version": 4})
        self.assertTrue(cfg["save_audio"])
        self.assertTrue(saved["save_audio"])


class SaveAudioDefaultTest(unittest.TestCase):
    def test_new_install_has_save_audio_off(self):
        """全新安装不写语音，用户需要时再在设置里打开。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            with patch("saymore.config.CONFIG_PATH", config_path):
                cfg = load_config()
            self.assertFalse(cfg["save_audio"])
            self.assertFalse(json.loads(config_path.read_text(encoding="utf-8"))["save_audio"])


class LogInputTextDefaultTest(unittest.TestCase):
    def test_log_input_text_is_on_by_default(self):
        """默认保留识别原文，和之前的行为一致；需要隐私时再关闭。"""
        self.assertTrue(DEFAULT_CONFIG["log_input_text"])

    def test_old_config_without_key_gets_default_on(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            config_path.write_text(
                json.dumps({"ptt_key": "caps lock", "config_version": 4}),
                encoding="utf-8",
            )
            with patch("saymore.config.CONFIG_PATH", config_path):
                cfg = load_config()
            self.assertTrue(cfg["log_input_text"])
            self.assertTrue(json.loads(config_path.read_text(encoding="utf-8"))["log_input_text"])


class AutoSendDefaultTest(unittest.TestCase):
    def test_old_config_missing_auto_send_gets_default_on(self):
        """老配置没有 auto_send 时按默认开启补齐，升级前后行为一致。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            config_path.write_text(
                json.dumps({"ptt_key": "caps lock", "config_version": 4}),
                encoding="utf-8",
            )
            with patch("saymore.config.CONFIG_PATH", config_path):
                cfg = load_config()
            self.assertTrue(cfg["auto_send"])
            self.assertTrue(json.loads(config_path.read_text(encoding="utf-8"))["auto_send"])

    def test_explicit_auto_send_off_is_kept(self):
        """用户主动关掉自动发送后，重新加载仍保持关闭。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            config_path.write_text(json.dumps({"auto_send": False}), encoding="utf-8")
            with patch("saymore.config.CONFIG_PATH", config_path):
                cfg = load_config()
            self.assertFalse(cfg["auto_send"])
            self.assertFalse(json.loads(config_path.read_text(encoding="utf-8"))["auto_send"])


if __name__ == "__main__":
    unittest.main()
