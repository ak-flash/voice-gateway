from __future__ import annotations

import logging
from typing import Awaitable, Callable

import numpy as np

log = logging.getLogger("tts")

TTS_RATE = 24000
VOICE_RATE = 24000
VOICE_CHUNK_BYTES = 4800  # 100 мс @ 24 кГц mono s16le


def float32_to_s16le(samples: np.ndarray) -> bytes:
    arr = np.asarray(samples, dtype=np.float32)
    arr = np.nan_to_num(arr, nan=0.0, posinf=1.0, neginf=-1.0)
    out = np.clip(arr, -1.0, 1.0) * 32767.0
    return out.astype("<i2").tobytes()


def s16le_to_float32(pcm: bytes) -> np.ndarray:
    if len(pcm) % 2:
        pcm = pcm[:-1]
    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0


def resample_pcm16(pcm: bytes, src_rate: int, dst_rate: int) -> bytes:
    if not pcm or src_rate == dst_rate:
        return pcm
    if len(pcm) % 2:
        pcm = pcm[:-1]
    src = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    if len(src) == 0:
        return b""
    out_len = max(1, int(round(len(src) * dst_rate / src_rate)))
    x_old = np.linspace(0.0, 1.0, len(src), endpoint=False)
    x_new = np.linspace(0.0, 1.0, out_len, endpoint=False)
    out = np.interp(x_new, x_old, src)
    return np.clip(out, -32768, 32767).astype("<i2").tobytes()


class TtsPipeline:
    """Преобразует float32 24 кГц от GigaEdge TTS в s16le для колонки и режет на чанки."""

    def __init__(
        self,
        *,
        source_rate: int = TTS_RATE,
        target_rate: int = VOICE_RATE,
        chunk_bytes: int = VOICE_CHUNK_BYTES,
        on_voice_pcm: Callable[[bytes], Awaitable[None]] | None = None,
        on_clear_voice: Callable[[], Awaitable[None]] | None = None,
    ):
        self.source_rate = source_rate
        self.target_rate = target_rate
        self.chunk_bytes = chunk_bytes
        self._on_voice_pcm = on_voice_pcm
        self._on_clear_voice = on_clear_voice
        self._pending: dict[str, bytearray] = {}
        self._active_ids: set[str] = set()
        self.chunks_sent = 0
        self.bytes_sent = 0

    @property
    def active_ids(self) -> set[str]:
        return set(self._active_ids)

    async def on_start(self, request_id: str, sample_rate: int | None = None) -> None:
        self._pending[request_id] = bytearray()
        self._active_ids.add(request_id)
        if sample_rate and sample_rate != self.source_rate:
            self.source_rate = sample_rate

    async def on_chunk(self, request_id: str, samples: np.ndarray, is_last: bool) -> None:
        pcm = float32_to_s16le(samples)
        if self.source_rate != self.target_rate:
            pcm = resample_pcm16(pcm, self.source_rate, self.target_rate)
        buf = self._pending.setdefault(request_id, bytearray())
        buf.extend(pcm)
        await self._flush_chunks(request_id, buf, final=is_last)
        if is_last:
            self._pending.pop(request_id, None)
            self._active_ids.discard(request_id)

    async def on_end(self, request_id: str) -> None:
        buf = self._pending.pop(request_id, None)
        self._active_ids.discard(request_id)
        if buf:
            await self._emit(bytes(buf))

    async def _flush_chunks(self, request_id: str, buf: bytearray, *, final: bool) -> None:
        while len(buf) >= self.chunk_bytes:
            chunk = bytes(buf[: self.chunk_bytes])
            del buf[: self.chunk_bytes]
            await self._emit(chunk)
        if final and len(buf) > 0:
            chunk = bytes(buf)
            buf.clear()
            await self._emit(chunk)

    async def _emit(self, pcm: bytes) -> None:
        if not pcm or self._on_voice_pcm is None:
            return
        await self._on_voice_pcm(pcm)
        self.chunks_sent += 1
        self.bytes_sent += len(pcm)

    async def cancel(self, request_id: str | None = None) -> None:
        if request_id:
            self._pending.pop(request_id, None)
            self._active_ids.discard(request_id)
        else:
            self._pending.clear()
            self._active_ids.clear()
        if self._on_clear_voice is not None:
            await self._on_clear_voice()
