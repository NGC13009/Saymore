"""日志脱敏：开关打开保留原文，关闭后任何用户输入都只留一个 *。"""
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from saymore import privacy
from saymore.audio import log as audio_log


class LogInputTextTest(unittest.TestCase):
    def tearDown(self):
        privacy.configure(True)  # 全局状态，别影响其他用例

    def test_enabled_keeps_original_text(self):
        privacy.configure(True)
        self.assertEqual(privacy.redact("你好，世界"), "你好，世界")
        self.assertEqual(privacy.redact_repr("你好，世界"), repr("你好，世界"))

    def test_disabled_replaces_text_with_single_mask(self):
        """不按长度展开，避免从日志字数还原输入内容。"""
        privacy.configure(False)
        self.assertEqual(privacy.redact("你好，世界"), "*")
        self.assertEqual(privacy.redact(""), "*")
        self.assertEqual(privacy.redact_repr("你好，世界"), repr("*"))
        self.assertEqual(privacy.redact_repr(""), repr("*"))


class AudioLogTextTest(unittest.TestCase):
    def tearDown(self):
        privacy.configure(True)
        audio_log.ROOT = self._old_root

    def setUp(self):
        self._old_root = audio_log.ROOT

    def _saved_text(self, text):
        with tempfile.TemporaryDirectory() as tmpdir:
            audio_log.ROOT = Path(tmpdir)
            audio_log.save(np.zeros(160, dtype=np.float32), 16000, text, 0.9)
            line = json.loads((Path(tmpdir) / "asr_log.jsonl").read_text(encoding="utf-8"))
        return line["text"]

    def test_enabled_keeps_text(self):
        privacy.configure(True)
        self.assertEqual(self._saved_text("真实输入"), "真实输入")

    def test_disabled_masks_text(self):
        privacy.configure(False)
        self.assertEqual(self._saved_text("真实输入"), "*")


if __name__ == "__main__":
    unittest.main()
