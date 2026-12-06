"""麦克风采集与切句。

Recorder 只在按住说话期间打开音频流，按静音/VAD 切句，每句回调 on_segment
(在 PortAudio 线程，只入队)；松开按键后 stop() 关闭麦克风。
build_vad 造 Silero VAD。参数由主程序传入，路径解析复用 paths._resolve。
"""
import sys

import numpy as np
import sounddevice as sd

from saymore.paths import _resolve


class Recorder:
    """按住说话期间采集麦克风音频，并按静音停顿切句。

    每检测到一段满足时长的语音后跟随足够长的静音，就调用 on_segment(audio)
    把这一句交出去（在 PortAudio 回调线程，必须轻量，只入队不做转写）。
    start() 打开音频流，stop() 关闭并释放麦克风，同时把缓冲里剩余的语音作为
    最后一句补发。
    """

    def __init__(self, sample_rate, on_segment, silence_rms, silence_seconds, min_segment_seconds,
                 max_segment_seconds=15.0, on_block=None, on_speech=None, vad=None, device=None):
        self.sample_rate = sample_rate
        self.device = device  # None=系统默认；否则按名字匹配（不匹配则退默认）
        self.on_segment = on_segment
        self.on_block = on_block   # 每个原始音频块都回调一次（用于记录音量波形）
        self.on_speech = on_speech # 检测到说话声时回调（用于面板/悬浮窗状态）
        self.silence_rms = silence_rms
        self.silence_samples = int(silence_seconds * sample_rate)
        self.min_samples = int(min_segment_seconds * sample_rate)
        self.max_samples = int(max_segment_seconds * sample_rate)
        # sherpa-onnx VoiceActivityDetector 或 None（None 时回退 RMS 能量判静音 + 自管切句）
        self.vad = vad
        self._stream = None
        self._reset_buf()

    def _reset_buf(self):
        # RMS 回退路径的状态
        self._buf = []
        self._buf_len = 0
        self._trailing_silence = 0
        self._has_speech = False
        # VAD 路径的状态：跟踪 is_speech_detected 的边沿，用来只在起说时触发 on_speech
        self._was_detecting = False
        if self.vad is not None:
            self.vad.reset()

    def _callback(self, indata, frames, time_info, status):
        if status:
            print(f"[audio] {status}", file=sys.stderr)
        block = indata[:, 0].copy()
        if block.size == 0:
            return
        if self.on_block is not None:
            self.on_block(block)

        if self.vad is not None:
            # VAD 路径：把音频喂给 VoiceActivityDetector，它内部按 min_silence_duration 平滑，
            # 抖一两下不会归零静音倒计时。直接吐"完整语音段"给我们，不用自己管切句。
            self.vad.accept_waveform(block)
            detecting = self.vad.is_speech_detected()
            # 起说边沿（False→True）：刷新活动状态
            if detecting and not self._was_detecting and self.on_speech is not None:
                self.on_speech()
            self._was_detecting = detecting
            # 排空所有已完成段
            while not self.vad.empty():
                seg = np.asarray(self.vad.front.samples, dtype=np.float32)
                self.vad.pop()
                if seg.size >= self.min_samples:
                    self.on_segment(seg)
            return

        # RMS 回退路径（原逻辑）
        self._buf.append(block)
        self._buf_len += block.size
        rms = float(np.sqrt(np.mean(block ** 2)))
        if rms >= self.silence_rms:
            self._has_speech = True
            self._trailing_silence = 0
            if self.on_speech is not None:
                self.on_speech()
        else:
            self._trailing_silence += block.size
            if (self._has_speech
                    and self._trailing_silence >= self.silence_samples
                    and self._buf_len >= self.min_samples):
                self._flush_rms()
        if self._has_speech and self._buf_len >= self.max_samples:
            self._flush_rms()
        elif not self._has_speech and self._buf_len > self.max_samples:
            last = self._buf[-1]
            self._buf = [last]
            self._buf_len = last.size
            self._trailing_silence = min(self._trailing_silence, last.size)

    def _flush_rms(self):
        seg = np.concatenate(self._buf).astype(np.float32)
        self._buf = []
        self._buf_len = 0
        self._trailing_silence = 0
        self._has_speech = False
        self.on_segment(seg)

    def start(self):
        self._reset_buf()
        self._stream = sd.InputStream(
            samplerate=self.sample_rate,
            channels=1,
            dtype="float32",
            device=self._resolve_device(),
            callback=self._callback,
        )
        self._stream.start()

    def _resolve_device(self):
        """把配置里的设备名解析成 sounddevice 的设备索引；找不到就 None（走系统默认）。"""
        if not self.device:
            return None
        try:
            for i, d in enumerate(sd.query_devices()):
                if d.get("max_input_channels", 0) > 0 and d["name"] == self.device:
                    return i
        except Exception:
            pass
        print(f"[warn] 输入设备 {self.device!r} 不存在，回退到系统默认", file=sys.stderr)
        return None

    def stop(self):
        """停止采集，把剩余语音作为最后一句补发（若够长）。"""
        if self._stream is not None:
            self._stream.stop()   # 等回调跑完，之后缓冲不再变化
            self._stream.close()
            self._stream = None
        if self.vad is not None:
            self.vad.flush()
            while not self.vad.empty():
                seg = np.asarray(self.vad.front.samples, dtype=np.float32)
                self.vad.pop()
                if seg.size >= self.min_samples:
                    self.on_segment(seg)
            self._reset_buf()
            return
        if self._has_speech and self._buf_len >= self.min_samples:
            self._flush_rms()
        else:
            self._reset_buf()


def build_vad(cfg):
    """构建 sherpa-onnx VoiceActivityDetector（Silero VAD v5，高级接口带内置平滑）。
    模型文件不存在则返回 None，Recorder 回退到 RMS。
    用高级接口而非 VadModel.is_speech：低级接口每 32ms 一个原始概率会抖动，安静时也会不定期过阈，
    我们自管静音倒计时就永远归零、段永远不 flush；高级接口按 min_silence_duration 平滑，抗抖动。
    """
    path_str = cfg.get("vad_model", "")
    if not path_str:
        return None
    path = _resolve(path_str)
    if not path.exists():
        print(f"[warn] Silero VAD 模型不存在 ({path})，切句回退到 RMS 能量阈值。"
              f"下载：https://github.com/snakers4/silero-vad/raw/master/src/silero_vad/data/silero_vad.onnx")
        return None
    try:
        import sherpa_onnx
        silero = sherpa_onnx.SileroVadModelConfig(
            model=str(path),
            threshold=float(cfg.get("vad_threshold", 0.5)),
            min_silence_duration=float(cfg.get("silence_seconds", 1.0)),
            # 硬编码 0.15s：只挡真正的脉冲噪声（键盘啪一下），不牵连"继续/发送"这类 250~350ms 短词。
            # 与 min_segment_seconds（Recorder 后置过滤）解耦——后者太大会把整段短词丢掉。
            min_speech_duration=0.15,
            window_size=512,
            max_speech_duration=float(cfg.get("max_segment_seconds", 15.0)),
        )
        vad_cfg = sherpa_onnx.VadModelConfig(
            silero_vad=silero,
            sample_rate=int(cfg.get("sample_rate", 16000)),
            num_threads=1,
            provider="cpu",
        )
        detector = sherpa_onnx.VoiceActivityDetector(vad_cfg, buffer_size_in_seconds=30)
        print(f"[info] 已加载 Silero VAD（阈值 {cfg.get('vad_threshold', 0.5)}，"
              f"静音 {cfg.get('silence_seconds', 1.0)}s，最短 {cfg.get('min_segment_seconds', 0.4)}s）")
        return detector
    except Exception as e:
        print(f"[warn] 加载 Silero VAD 失败，回退到 RMS：{e}")
        return None
