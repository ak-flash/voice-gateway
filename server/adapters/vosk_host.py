from __future__ import annotations

"""Vosk-хост для локального тестирования: реальный ASR Vosk вместо моделей GigaEdge.

Реализует тот же интерфейс, что MockGigaEdgeHost/GigaEdgeIpcHost: принимает 50-мс тики
float32 от gateway, распознаёт речь через Vosk и отдаёт query_text/session_event.
HA и TTS остаются mock-заглушками — это тестовый/baseline-режим (`GIGAEDGE_HOST_MODE=vosk`).
"""
import asyncio
import logging
from typing import Any, Sequence

import numpy as np

from server.adapters.mock_host import MockGigaEdgeHost
from server.providers.asr_vosk import VoskAsr

log = logging.getLogger("vosk-host")


def float32_to_pcm16(pcm: bytes | np.ndarray) -> bytes:
    arr = np.asarray(pcm, dtype=np.float32)
    if arr.size == 0:
        return b""
    arr = np.nan_to_num(arr, nan=0.0, posinf=1.0, neginf=-1.0)
    arr = np.clip(arr, -1.0, 1.0)
    return (arr * 32767.0).astype("<i2").tobytes()


class VoskHost(MockGigaEdgeHost):
    """Stand-in host с настоящим Vosk ASR; TTS/HA — как в MockGigaEdgeHost."""

    def __init__(
        self,
        model_dir: str,
        *,
        wake_words: Sequence[str] = (),
        sample_rate: int = 16000,
        **kwargs: Any,
    ):
        super().__init__(**kwargs)
        self.asr = VoskAsr(model_dir, sample_rate=sample_rate, wake_words=wake_words)
        self._rec: Any | None = None
        self._audio_lock = asyncio.Lock()
        self.chunks_seen = 0

    async def start(self) -> None:
        await super().start()
        log.info("VoskHost запущен (ASR=Vosk, модель=%s)", self.asr.model_dir)

    async def audio_start(self, **kwargs: Any) -> None:
        async with self._audio_lock:
            self.audio_started = True
            self.chunks_seen = 0
            self._rec = await asyncio.to_thread(self.asr.new_recognizer)
            # Аудио не сохраняем (приватность): оставляем список пустым.
            self.audio_chunks.clear()

    async def audio_chunk(self, tick: np.ndarray, seq: int = 0) -> None:
        async with self._audio_lock:
            if not self.audio_started or self._rec is None:
                return
            pcm16 = float32_to_pcm16(tick)
            self.chunks_seen += 1
            text = await asyncio.to_thread(self.asr.accept, self._rec, pcm16)
        if text:
            await self._emit_text(text)

    async def audio_stop(self) -> None:
        async with self._audio_lock:
            rec = self._rec
            self._rec = None
            self.audio_started = False
            text = await asyncio.to_thread(self.asr.finalize, rec) if rec is not None else ""
        if text:
            await self._emit_text(text)

    async def _emit_text(self, raw_text: str) -> None:
        text = self.asr.filter_wake(raw_text)
        if not text:
            log.debug("Vosk: фраза без команды/wake word (%d символов)", len(raw_text))
            return
        log.info("Vosk ASR: распознана команда (%d символов)", len(text))
        if self.on_session_event:
            await self.on_session_event("STARTED", "s1")
        if self.on_query_text:
            await self.on_query_text(text, "s1")
        if self.on_session_event:
            await self.on_session_event("REPLY", "s1")
