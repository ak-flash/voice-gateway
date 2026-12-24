from __future__ import annotations

from dataclasses import dataclass, asdict

import numpy as np

SAMPLE_RATE = 16000
TICK_MS = 50
TICK_SAMPLES = 800
FRAME_BYTES_50MS = 1600  # mono s16le
FRAME_BYTES_40MS = 1280  # compat


@dataclass
class RebufferStats:
    pushes: int = 0
    ticks: int = 0
    input_samples: int = 0
    output_samples: int = 0
    underruns: int = 0
    overruns: int = 0
    dropped_samples: int = 0
    inserted_samples: int = 0
    seq_gaps: int = 0

    def as_dict(self) -> dict[str, int]:
        return asdict(self)


class Rebuffer:
    """Принимает s16le mono 16 кГц, отдаёт ровно 800 сэмплов float32 на тик.

    Обрабатывает compat-кадры 40 мс, переполнение (drop oldest), недобор (insert zeros)
    и разрывы таймстампов (seq/ts gaps).
    """

    def __init__(
        self,
        *,
        sample_rate: int = SAMPLE_RATE,
        tick_samples: int = TICK_SAMPLES,
        max_buffer_ms: int = 200,
    ):
        self.sample_rate = sample_rate
        self.tick_samples = tick_samples
        self.max_samples = max(tick_samples, int(sample_rate * max_buffer_ms / 1000))
        self._buf = np.empty(0, dtype=np.int16)
        self._last_ts_ms: int | None = None
        self._last_seq: int | None = None
        self.stats = RebufferStats()

    def push(self, pcm_s16le: bytes, *, seq: int | None = None, ts_ms: int | None = None) -> list[np.ndarray]:
        if len(pcm_s16le) % 2:
            pcm_s16le = pcm_s16le[:-1]
        if not pcm_s16le:
            return []
        samples = np.frombuffer(pcm_s16le, dtype="<i2").astype(np.int16, copy=True)
        self.stats.pushes += 1
        self.stats.input_samples += len(samples)

        if ts_ms is not None and self._last_ts_ms is not None:
            delta_ms = ts_ms - self._last_ts_ms
            if delta_ms > 0:
                expected = int(round(self.sample_rate * delta_ms / 1000))
                missing = expected - len(samples)
                # Джиттер timestamp агента (планировщик/сеть) не должен порождать вставку нулей:
                # реально потерянный кадр 40-50 мс даёт пропуск >= 640 сэмплов.
                jitter_tolerance = max(int(self.sample_rate * 5 / 1000), int(self.tick_samples * 0.4))
                if missing > jitter_tolerance:
                    # потерянные сэмплы: ограничиваем вставку разумным максимумом
                    gap = min(missing, self.max_samples)
                    samples = np.concatenate([samples, np.zeros(gap, dtype=np.int16)])
                    self.stats.inserted_samples += gap
                    self.stats.seq_gaps += 1
                elif missing < -self.tick_samples:
                    self.stats.seq_gaps += 1
        self._last_ts_ms = ts_ms if ts_ms is not None else self._last_ts_ms
        if seq is not None:
            if self._last_seq is not None and seq > self._last_seq + 1:
                self.stats.seq_gaps += 1
            self._last_seq = seq

        if len(samples):
            self._buf = np.concatenate([self._buf, samples]) if len(self._buf) else samples
        if len(self._buf) > self.max_samples:
            drop = len(self._buf) - self.max_samples
            self._buf = self._buf[drop:]
            self.stats.overruns += 1
            self.stats.dropped_samples += int(drop)

        ticks: list[np.ndarray] = []
        while len(self._buf) >= self.tick_samples:
            chunk = self._buf[: self.tick_samples].astype(np.float32) / 32768.0
            self._buf = self._buf[self.tick_samples :]
            ticks.append(chunk)
            self.stats.ticks += 1
            self.stats.output_samples += len(chunk)
        return ticks

    def pull_tick(self) -> np.ndarray:
        """Запросить тик по расписанию; при нехватке — вставить нули (underrun)."""
        if len(self._buf) >= self.tick_samples:
            chunk = self._buf[: self.tick_samples].astype(np.float32) / 32768.0
            self._buf = self._buf[self.tick_samples :]
        else:
            have = len(self._buf)
            pad = self.tick_samples - have
            chunk = np.zeros(self.tick_samples, dtype=np.float32)
            if have:
                chunk[:have] = self._buf.astype(np.float32) / 32768.0
                self._buf = self._buf[:0]
            self.stats.underruns += 1
            self.stats.inserted_samples += pad
        self.stats.ticks += 1
        self.stats.output_samples += len(chunk)
        return chunk

    def reset(self) -> None:
        self._buf = np.empty(0, dtype=np.int16)
        self._last_ts_ms = None
        self._last_seq = None

    def buffered_samples(self) -> int:
        return int(len(self._buf))

    def to_float32_le(self, tick: np.ndarray) -> bytes:
        return np.asarray(tick, dtype="<f4").tobytes()
