from __future__ import annotations

import asyncio
import logging
import math
import time
from typing import Any, Awaitable, Callable

import numpy as np

log = logging.getLogger("mock-host")

TTS_RATE = 24000


class MockGigaEdgeHost:
    """In-process имитация giga-edge-host для dev/тестов: ASR-скрипт, HA-ответ, TTS-тон."""

    def __init__(self, *, tts_seconds: float = 0.1, tts_chunk_samples: int = 1600):
        self.on_query_text: Callable[[str, str], Awaitable[None]] | None = None
        self.on_session_event: Callable[[str, str], Awaitable[None]] | None = None
        self.on_assistant_result: Callable[[dict[str, Any]], Awaitable[None]] | None = None
        self.on_tts_start: Callable[[dict[str, Any]], Awaitable[None]] | None = None
        self.on_tts_chunk: Callable[[str, np.ndarray, bool], Awaitable[None]] | None = None
        self.on_tts_end: Callable[[str], Awaitable[None]] | None = None
        self.on_error: Callable[[dict[str, Any]], Awaitable[None]] | None = None
        self.tts_seconds = tts_seconds
        self.tts_chunk_samples = tts_chunk_samples
        self.audio_chunks: list[np.ndarray] = []
        self.audio_started = False
        self.voice_played_count = 0
        self.cancelled: list[str] = []
        self.requests: list[dict[str, Any]] = []
        self.fail_tts = False
        self.unknown_function = False
        self._query_queue: asyncio.Queue[str] = asyncio.Queue()
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected

    async def start(self) -> None:
        self._connected = True
        log.info("MockGigaEdgeHost запущен")

    async def stop(self) -> None:
        self._connected = False

    async def inject_query_text(self, text: str, session_id: str = "s1") -> None:
        await self._query_queue.put(text)

    async def audio_start(self, **kwargs: Any) -> None:
        self.audio_started = True
        self.audio_chunks.clear()

    async def audio_chunk(self, tick: np.ndarray, seq: int = 0) -> None:
        self.audio_chunks.append(np.asarray(tick, dtype=np.float32))
        if not self._query_queue.empty():
            text = self._query_queue.get_nowait()
            if self.on_query_text:
                await self.on_query_text(text, "s1")

    async def audio_stop(self) -> None:
        self.audio_started = False

    async def text_request(self, request_id: str, text: str, **kwargs: Any) -> None:
        self.requests.append({"type": "text", "id": request_id, "text": text, **kwargs})
        await asyncio.sleep(0)
        unknown = self.unknown_function or any(w in text.lower() for w in ("неизвестн", "unknown"))
        result = {
            "id": request_id,
            "text": "Не понял команду, уточните" if unknown else f"Готово: {text}",
            "tool_called": not unknown,
            "unknown_function": unknown,
            "latency_ms": 1.0,
        }
        if self.on_assistant_result:
            await self.on_assistant_result(result)

    async def tts_request(self, request_id: str, text: str, voice: str = "voice_1") -> None:
        self.requests.append({"type": "tts", "id": request_id, "text": text, "voice": voice})
        if self.fail_tts:
            if self.on_error:
                await self.on_error({"code": "tts_failed", "message": "mock tts failure", "id": request_id})
            return
        if self.on_tts_start:
            await self.on_tts_start({"id": request_id, "sample_rate": TTS_RATE, "format": "f32le"})
        total = max(1, int(TTS_RATE * self.tts_seconds))
        n_chunks = max(1, math.ceil(total / self.tts_chunk_samples))
        for i in range(n_chunks):
            if request_id in self.cancelled:
                break
            start = i * self.tts_chunk_samples
            n = min(self.tts_chunk_samples, total - start)
            t = (np.arange(n, dtype=np.float32) + start) / TTS_RATE
            chunk = (0.1 * np.sin(2 * math.pi * 440 * t)).astype(np.float32)
            is_last = i == n_chunks - 1
            if self.on_tts_chunk:
                await self.on_tts_chunk(request_id, chunk, is_last)
        if self.on_tts_end:
            await self.on_tts_end(request_id)

    async def cancel(self, request_id: str | None = None) -> None:
        if request_id:
            self.cancelled.append(request_id)

    async def voice_played(self) -> None:
        self.voice_played_count += 1
