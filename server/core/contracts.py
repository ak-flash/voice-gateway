from __future__ import annotations

"""Контракты модулей и провайдеров voice-gateway.

Модули реестра реализуют ``ManagedModule`` (см. ``server.core.registry``):
``setup() -> None``, ``start() -> None``, ``stop() -> None``, ``health() -> ModuleHealth``.
Ниже — протоколы внешних границ, чтобы подменять GigaEdge host, музыку и LLM в тестах.
"""
from typing import Any, AsyncIterator, Awaitable, Protocol

import numpy as np

from .types import Intent, ModuleHealth


class AsrClient(Protocol):
    """Потоковый ASR/wake-word клиент (реализуется GigaEdge host через IPC)."""

    async def audio_start(self, **kwargs: Any) -> None: ...
    async def audio_chunk(self, tick: np.ndarray, seq: int = 0) -> None: ...
    async def audio_stop(self) -> None: ...
    async def cancel(self, request_id: str | None = None) -> None: ...
    async def voice_played(self) -> None: ...


class LlmProvider(Protocol):
    """Внешний OpenAI-совместимый LLM — только общие вопросы."""

    @property
    def configured(self) -> bool: ...

    async def chat(self, messages: list[dict[str, str]], *, temperature: float = 0.2) -> Any: ...
    def stream_chat(self, messages: list[dict[str, str]]) -> AsyncIterator[str]: ...


class TtsClient(Protocol):
    """Синтез речи: текст → PCM (float32, sample_rate) и is_last."""

    async def tts_request(self, request_id: str, text: str, voice: str = "voice_2") -> None: ...
    async def cancel(self, request_id: str | None = None) -> None: ...


class MusicPlayer(Protocol):
    """Плеер Яндекс Музыки: методы возвращают dict с ok/text/error."""

    async def setup(self) -> None: ...
    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    def health(self) -> ModuleHealth: ...
    async def handle_intent(self, intent: Intent) -> dict[str, Any]: ...


PcmCallback = Awaitable[None]
