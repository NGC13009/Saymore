"""悬浮猫默认隐藏的可见性判定：只覆盖 state 条件，不创建窗口。"""
import unittest

from saymore.config import DEFAULT_CONFIG
from saymore.ui.overlay import overlay_should_show


class _Buffer:
    def __init__(self, text=""):
        self.text = text


def _state(**kw):
    state = {"mode": "awake", "status": "idle", "panel": _Buffer(),
             "runtime": {"ready": True}}
    state.update(kw)
    return state


class OverlayVisibilityTest(unittest.TestCase):
    def test_idle_with_empty_panel_is_hidden(self):
        self.assertFalse(overlay_should_show(_state(), now=100.0))

    def test_always_visible_overrides_everything(self):
        state = _state(overlay_always_visible=True)
        self.assertTrue(overlay_should_show(state, now=100.0))

    def test_voice_input_stages_are_visible(self):
        for key, value in (("recording", True), ("speaking", True),
                           ("status", "transcribing"), ("llm_busy", True),
                           ("panel_sending", True), ("rbuf", ["一句话"])):
            with self.subTest(key=key):
                self.assertTrue(overlay_should_show(_state(**{key: value}), now=100.0))

    def test_voice_input_popup_waits_for_show_delay(self):
        """录音开始后有短暂延迟才露脸，等麦克风真正开始采集。"""
        state = _state(recording=True, overlay_show_at=100.3)
        self.assertFalse(overlay_should_show(state, now=100.0))
        self.assertTrue(overlay_should_show(state, now=100.3))

    def test_show_delay_covers_fast_utterance_entering_transcribing(self):
        """开口很短、延迟未到就松手：识别阶段同样继续等，避免窗口闪一下才出现。"""
        state = _state(recording=False, status="transcribing", overlay_show_at=100.3)
        self.assertFalse(overlay_should_show(state, now=100.1))
        self.assertTrue(overlay_should_show(state, now=100.3))

    def test_show_delay_does_not_hide_cached_text_or_warning(self):
        """缓存/告警不是语音输入起点，不能被延迟门控藏起来。"""
        state = _state(recording=True, overlay_show_at=101.0, panel=_Buffer("待发送"))
        self.assertTrue(overlay_should_show(state, now=100.0))
        state = _state(recording=True, overlay_show_at=101.0,
                       warn=("没找到输入框", 110.0))
        self.assertTrue(overlay_should_show(state, now=100.0))

    def test_unsent_panel_text_keeps_window_visible(self):
        """发送失败/置信度不足时缓存还在，必须让用户看得到。"""
        self.assertTrue(overlay_should_show(_state(panel=_Buffer("待发送")), now=100.0))

    def test_warning_is_visible_until_it_expires(self):
        state = _state(warn=("没找到输入框", 110.0))
        self.assertTrue(overlay_should_show(state, now=100.0))
        self.assertFalse(overlay_should_show(state, now=110.0))

    def test_nod_animation_stays_visible_after_send(self):
        state = _state(nod_until=101.0)
        self.assertTrue(overlay_should_show(state, now=100.0))
        self.assertFalse(overlay_should_show(state, now=101.0))

    def test_editing_panel_is_visible(self):
        self.assertTrue(overlay_should_show(_state(), now=100.0, editing=True))

    def test_startup_loading_and_download_are_visible(self):
        self.assertTrue(overlay_should_show(_state(warming=True), now=100.0))
        self.assertTrue(overlay_should_show(_state(runtime={"ready": False}), now=100.0))

    def test_main_window_open_shows_overlay(self):
        self.assertTrue(overlay_should_show(_state(main_open=True), now=100.0))

    def test_default_config_keeps_overlay_hidden_by_default(self):
        self.assertFalse(DEFAULT_CONFIG["overlay_always_visible"])

    def test_default_show_delay_is_three_tenths(self):
        self.assertEqual(DEFAULT_CONFIG["overlay_delay_seconds"], 0.3)


if __name__ == "__main__":
    unittest.main()
