from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable

import numpy as np

from .ipc import IpcConnection, connect_unix

log = logging.getLogger("ipc-host")


class GigaEdgeIpcHost:
    """Клиент реального C++ host через Unix socket IPC v1."""

    def __init__(self, socket_path: str, *, reconnect_delay_s: float = 2.0):
        self.socket_path = socket_path
        self.reconnect_delay_s = reconnect_delay_s
        self.on_query_text: Callable[[str, str], Awaitable[None]] | None = None
        self.on_session_event: Callable[[str, str], Awaitable[None]] | None = None
        self.on_assistant_result: Callable[[dict[str, Any]], Awaitable[None]] | None = None
        self.on_tts_start: Callable[[dict[str, Any]], Awaitable[None]] | None = None
        self.on_tts_chunk: Callable[[str, np.ndarray, bool], Awaitable[None]] | None = None
        self.on_tts_end: Callable[[str], Awaitable[None]] | None = None
        self.on_error: Callable[[dict[str, Any]], Awaitable[None]] | None = None
        self._conn: IpcConnection | None = None
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._connected = False
        self._pending_tts: dict[str, dict[str, Any]] | None = None

    @property
    def connected(self) -> bool:
        return self._connected

    async def start(self) -> None:
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="ipc-host-client")

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                conn = await connect_unix(self.socket_path)
                await conn.handshake_client()
                self._conn = conn
                self._connected = True
                log.info("IPC host подключён: %s", self.socket_path)
                while not self._stop.is_set():
                    frame = await conn.recv()
                    if frame.kind == 1:
                        meta = frame.json()
                        if meta.get("type") == "tts_audio":
                            # Формат IPC v1: JSON-метаданные, затем бинарный фрейм float32 LE.
                            self._pending_tts = meta
                        else:
                            await self._dispatch(meta)
                    elif frame.kind == 2:
                        meta = self._pending_tts
                        self._pending_tts = None
                        if meta is not None and self.on_tts_chunk:
                            arr = np.frombuffer(frame.payload, dtype="<f4")
                            await self.on_tts_chunk(
                                str(meta.get("id", "")), arr, bool(meta.get("is_last"))
                            )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if self._connected:
                    log.warning("IPC host соединение потеряно: %s", exc)
            finally:
                self._connected = False
                if self._conn is not None:
                    await self._conn.close()
                    self._conn = None
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.reconnect_delay_s)
            except asyncio.TimeoutError:
                pass

    async def _dispatch(self, msg: dict[str, Any]) -> None:
        t = msg.get("type")
        if t == "query_text" and self.on_query_text:
            await self.on_query_text(msg.get("text", ""), msg.get("session_id", "default"))
        elif t == "session_event" and self.on_session_event:
            await self.on_session_event(msg.get("event", ""), msg.get("session_id", "default"))
        elif t == "assistant_result" and self.on_assistant_result:
            await self.on_assistant_result(msg)
        elif t == "tts_start" and self.on_tts_start:
            await self.on_tts_start(msg)
        elif t == "heartbeat":
            pass
        elif t == "tts_end" and self.on_tts_end:
            await self.on_tts_end(msg.get("id", ""))
        elif t == "error" and self.on_error:
            await self.on_error(msg)

    async def _ensure(self) -> IpcConnection:
        if self._conn is None:
            raise RuntimeError("IPC host не подключён")
        return self._conn

    async def audio_start(self, **kwargs: Any) -> None:
        conn = await self._ensure()
        await conn.send_json({"type": "audio_start", "rate": 16000, "channels": 1, "format": "f32le", "tick_ms": 50, **kwargs})

    async def audio_chunk(self, tick: np.ndarray, seq: int = 0) -> None:
        conn = await self._ensure()
        data = np.asarray(tick, dtype="<f4").tobytes()
        await conn.send_json({"type": "audio_chunk", "seq": seq, "samples": len(tick)})
        await conn.send_binary(data)

    async def audio_stop(self) -> None:
        conn = await self._ensure()
        await conn.send_json({"type": "audio_stop"})

    async def text_request(self, request_id: str, text: str, **kwargs: Any) -> None:
        conn = await self._ensure()
        await conn.send_json({"type": "text_request", "id": request_id, "text": text, "input": "text", **kwargs})

    async def tts_request(self, request_id: str, text: str, voice: str = "voice_2") -> None:
        conn = await self._ensure()
        await conn.send_json({"type": "tts_request", "id": request_id, "text": text, "voice": voice})

    async def cancel(self, request_id: str | None = None) -> None:
        conn = await self._ensure()
        await conn.send_json({"type": "cancel", "id": request_id})

    async def voice_played(self) -> None:
        if self._conn is not None:
            await self._conn.send_json({"type": "voice_played"})

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        if self._conn:
            await self._conn.close()
            self._conn = None
        self._connected = False
