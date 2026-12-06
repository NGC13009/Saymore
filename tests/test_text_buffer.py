import unittest

from saymore.ui.panel import TextBuffer


class FlushWithoutPolishTest(unittest.TestCase):
    def make(self, polish=True):
        calls = []
        pasted = []

        def fake_polish(text, mode):
            calls.append((text, mode))
            return f"[整理]{text}", 0.9

        buf = TextBuffer(
            polish=fake_polish,
            paste=pasted.append,
            quiet_seconds=999,
            polish_mode="小范围整理",
        )
        return buf, calls, pasted

    def test_flush_without_polish_pastes_raw_text(self):
        """关闭自动整理时，发送必须直接提交识别原文，不调用整理模型。"""
        buf, calls, pasted = self.make()
        buf.add("你好，世界。")
        self.assertTrue(buf.flush_all(polish=False))
        self.assertEqual(calls, [])
        self.assertEqual(pasted, ["你好，世界。"])
        self.assertEqual(buf.text, "")

    def test_flush_with_polish_still_uses_model(self):
        """开启自动整理时保持原行为：先整理全文再提交。"""
        buf, calls, pasted = self.make()
        buf.add("你好，世界。")
        self.assertTrue(buf.flush_all(polish=True))
        self.assertEqual(calls, [("你好，世界。", "小范围整理")])
        self.assertEqual(pasted, ["[整理]你好，世界。"])

    def test_flush_without_polish_keeps_manually_polished_text(self):
        """手动整理过的冻结文本不因自动整理关闭而被二次处理。"""
        buf, calls, pasted = self.make()
        buf.integrate("已经手动整理好的文本。")
        self.assertTrue(buf.flush_all(polish=False))
        self.assertEqual(calls, [])
        self.assertEqual(pasted, ["已经手动整理好的文本。"])


if __name__ == "__main__":
    unittest.main()
