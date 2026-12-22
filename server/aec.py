import math
import threading

import numpy as np
from livekit import rtc

FRAME_SAMPLES_10MS = 160  # 10ms @ 16kHz


class EchoCanceller:
    """WebRTC AEC3 echo canceller fed by hardware-synchronized 3ch (mic0, mic1, ref) audio."""

    def __init__(self, stream_delay_ms: int = 40, use_dual_mic: bool = True, output_gain: float = 8.0):
        self._stream_delay_ms = int(stream_delay_ms)
        self._use_dual_mic = bool(use_dual_mic)
        self._output_gain = float(output_gain)
        self._lock = threading.Lock()
        self._last_erle_db: float = 0.0
        self._apm = self._create_apm()

    def _create_apm(self) -> rtc.AudioProcessingModule:
        apm = rtc.AudioProcessingModule(
            echo_cancellation=True,
            noise_suppression=False,
            high_pass_filter=True,
            auto_gain_control=False,
        )
        apm.set_stream_delay_ms(self._stream_delay_ms)
        return apm

    @property
    def stream_delay_ms(self) -> int:
        return self._stream_delay_ms

    @property
    def output_gain(self) -> float:
        return self._output_gain

    @property
    def last_erle_db(self) -> float:
        return self._last_erle_db

    def reset(self) -> None:
        with self._lock:
            self._apm = self._create_apm()
            self._last_erle_db = 0.0

    def process_3ch_40ms(
        self, pcm_3ch: bytes, gain_override: float | None = None
    ) -> tuple[bytes, bytes, float, float]:
        """Process 3ch s16le (mic0, mic1, ref) 16kHz -> (clean_1ch, ref_1ch, raw_rms, clean_rms)."""
        usable = len(pcm_3ch) - (len(pcm_3ch) % 6)
        if usable <= 0:
            return b"", b"", 0.0, 0.0

        ch3 = np.frombuffer(pcm_3ch[:usable], dtype=np.int16).reshape(-1, 3)
        if self._use_dual_mic:
            mic = ((ch3[:, 0].astype(np.int32) + ch3[:, 1].astype(np.int32)) // 2).astype(np.int16)
        else:
            mic = ch3[:, 0]
        ref = ch3[:, 2]

        n_samples = len(ref)
        n_frames = n_samples // FRAME_SAMPLES_10MS
        if n_frames <= 0:
            return b"", b"", 0.0, 0.0

        raw_rms = float(np.sqrt(np.mean(mic[: n_frames * FRAME_SAMPLES_10MS].astype(np.float64) ** 2)))
        ref_rms = float(np.sqrt(np.mean(ref[: n_frames * FRAME_SAMPLES_10MS].astype(np.float64) ** 2)))

        out_chunks: list[np.ndarray] = []
        with self._lock:
            for i in range(n_frames):
                s = i * FRAME_SAMPLES_10MS
                e = s + FRAME_SAMPLES_10MS
                ref_frame = rtc.AudioFrame(ref[s:e].tobytes(), 16000, 1, FRAME_SAMPLES_10MS)
                mic_frame = rtc.AudioFrame(mic[s:e].tobytes(), 16000, 1, FRAME_SAMPLES_10MS)
                self._apm.process_reverse_stream(ref_frame)
                self._apm.process_stream(mic_frame)
                out_chunks.append(np.frombuffer(mic_frame.data, dtype=np.int16))

        clean = np.concatenate(out_chunks)
        clean_rms = float(np.sqrt(np.mean(clean.astype(np.float64) ** 2)))
        if ref_rms > 150.0 and raw_rms > 10.0:
            self._last_erle_db = round(20.0 * math.log10(max(raw_rms, 1.0) / max(clean_rms, 1.0)), 2)
        gain = self._output_gain if gain_override is None else float(gain_override)
        if gain != 1.0:
            clean = np.clip(clean.astype(np.float32) * gain, -32768, 32767).astype(np.int16)
        return clean.tobytes(), ref[: n_frames * FRAME_SAMPLES_10MS].tobytes(), raw_rms, clean_rms
