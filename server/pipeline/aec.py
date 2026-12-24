from __future__ import annotations

import logging

import numpy as np

log = logging.getLogger("aec")


class AudioEnhancer:
    """AEC-адаптер: WebRTC AEC3 при наличии livekit и включённом флаге, иначе downmix."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        stream_delay_ms: int = 40,
        use_dual_mic: bool = True,
        output_gain: float = 12.0,
    ):
        self.enabled = enabled
        self.use_dual_mic = use_dual_mic
        self._aec = None
        self.last_erle_db = 0.0
        if enabled:
            try:
                from server.aec import EchoCanceller

                self._aec = EchoCanceller(
                    stream_delay_ms=stream_delay_ms,
                    use_dual_mic=use_dual_mic,
                    output_gain=output_gain,
                )
            except Exception as exc:  # livekit нет — не роняем контур
                log.warning("AEC3 недоступен (%s), используется downmix без эхоподавления", exc)
                self.enabled = False

    def process_3ch(self, pcm_3ch: bytes, *, gain_override: float | None = None) -> bytes:
        """s16le 3ch (mic0, mic1, ref) 16 кГц → s16le mono 16 кГц."""
        usable = len(pcm_3ch) - (len(pcm_3ch) % 6)
        if usable <= 0:
            return b""
        if self._aec is not None:
            clean, _ref, _raw_rms, _clean_rms = self._aec.process_3ch_40ms(
                pcm_3ch[:usable], gain_override=gain_override
            )
            self.last_erle_db = self._aec.last_erle_db
            return clean
        ch3 = np.frombuffer(pcm_3ch[:usable], dtype="<i2").reshape(-1, 3).astype(np.int32)
        if self.use_dual_mic:
            mono = ((ch3[:, 0] + ch3[:, 1]) // 2).astype(np.int16)
        else:
            mono = ch3[:, 0].astype(np.int16)
        return mono.tobytes()

    def process_1ch(self, pcm_mono: bytes) -> bytes:
        return pcm_mono
