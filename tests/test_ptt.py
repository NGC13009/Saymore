import unittest

from saymore.win.ptt import (PushToTalk, is_caps_lock_key, is_high_conflict_key,
                             key_checks, validate_key)


class FakeKey:
    def __init__(self):
        self.down = False

    def __call__(self):
        return self.down


class PushToTalkTests(unittest.TestCase):
    def make(self, hold=0.3):
        key = FakeKey()
        events = []
        ptt = PushToTalk(
            "f8", hold,
            on_start=lambda: events.append("start"),
            on_stop=lambda: events.append("stop"),
            is_down=key,
        )
        return ptt, key, events

    def test_tap_shorter_than_threshold_never_opens_mic(self):
        """按下不足阈值就松开时，不应触发 start/stop（麦克风保持关闭）。"""
        ptt, key, events = self.make(hold=0.3)
        ptt.poll(10.0)          # 未按下
        key.down = True
        ptt.poll(10.0)          # 按下，开始计时
        ptt.poll(10.29)         # 还不到 0.3s
        self.assertEqual(events, [])
        key.down = False
        ptt.poll(10.30)         # 阈值前松开：什么都不发生
        self.assertEqual(events, [])
        self.assertFalse(ptt.active)

    def test_hold_past_threshold_starts_and_release_stops(self):
        """按住达到阈值才开始录音；继续按住不重复触发；松开时停止。"""
        ptt, key, events = self.make(hold=0.3)
        key.down = True
        ptt.poll(20.0)
        ptt.poll(20.3)
        self.assertEqual(events, ["start"])
        self.assertTrue(ptt.active)
        ptt.poll(20.8)          # 仍按住：不重复 start
        self.assertEqual(events, ["start"])
        key.down = False
        ptt.poll(20.9)
        self.assertEqual(events, ["start", "stop"])
        self.assertFalse(ptt.active)

    def test_stop_while_active_closes_recording(self):
        """程序退出时若仍在录音，stop() 必须补一次 on_stop 关掉麦克风。"""
        ptt, key, events = self.make(hold=0.3)
        key.down = True
        ptt.poll(30.0)
        ptt.poll(30.3)
        self.assertEqual(events, ["start"])
        ptt.stop()
        self.assertEqual(events, ["start", "stop"])


class CapsLockRestoreTests(unittest.TestCase):
    def make(self, key="caps lock", hold=0.3):
        down = FakeKey()
        toggles = []
        events = []
        ptt = PushToTalk(
            key, hold,
            on_start=lambda: events.append("start"),
            on_stop=lambda: events.append("stop"),
            is_down=down,
            toggle_caps=lambda: toggles.append("toggle"),
        )
        return ptt, down, events, toggles

    def test_long_press_restores_caps_lock_on_release(self):
        """按住录音期间 Caps Lock 被切换过，松开时补一次切回原状态。"""
        ptt, down, events, toggles = self.make()
        down.down = True
        ptt.poll(10.0)
        ptt.poll(10.3)
        self.assertEqual(events, ["start"])
        down.down = False
        ptt.poll(10.4)
        self.assertEqual(events, ["start", "stop"])
        self.assertEqual(toggles, ["toggle"])

    def test_short_tap_keeps_normal_caps_lock_toggle(self):
        """不足阈值只是普通短按，不录音也不还原，保留正常大写锁定切换。"""
        ptt, down, events, toggles = self.make()
        down.down = True
        ptt.poll(20.0)
        down.down = False
        ptt.poll(20.1)
        self.assertEqual(events, [])
        self.assertEqual(toggles, [])

    def test_non_caps_key_never_toggles_caps(self):
        ptt, down, events, toggles = self.make(key="f8")
        down.down = True
        ptt.poll(30.0)
        ptt.poll(30.3)
        down.down = False
        ptt.poll(30.4)
        self.assertEqual(events, ["start", "stop"])
        self.assertEqual(toggles, [])

    def test_stop_while_active_restores_caps(self):
        ptt, down, events, toggles = self.make()
        down.down = True
        ptt.poll(40.0)
        ptt.poll(40.31)
        ptt.stop()
        self.assertEqual(events, ["start", "stop"])
        self.assertEqual(toggles, ["toggle"])


class KeyNameTests(unittest.TestCase):
    def test_right_alt_also_checks_alt_gr(self):
        """Windows 常把右 Alt 上报为 AltGr；默认按键两种名字都要能匹配。"""
        checks = key_checks("right alt")
        self.assertIn("alt gr", checks)
        self.assertIn("right alt", checks)

    def test_caps_lock_aliases(self):
        self.assertEqual(key_checks("capslock"), ["caps lock"])
        self.assertEqual(key_checks("caps_lock"), ["caps lock"])
        self.assertTrue(is_caps_lock_key("caps lock"))
        self.assertTrue(is_caps_lock_key("capslock"))
        self.assertFalse(is_caps_lock_key("f8"))

    def test_validate_key_rejects_empty(self):
        with self.assertRaises(ValueError):
            validate_key("")

    def test_high_conflict_modifier_detection(self):
        self.assertTrue(is_high_conflict_key("right alt"))
        self.assertFalse(is_high_conflict_key("f8"))


if __name__ == "__main__":
    unittest.main()
