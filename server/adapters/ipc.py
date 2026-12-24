from __future__ import annotations

import asyncio
import json
import logging
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

log = logging.getLogger("ipc")

FRAME_JSON = 0x01
FRAME_BIN = 0x02
MAX_JSON = 64 * 1024
MAX_BIN = 256 * 1024
PROTOCOL_VERSION = 1


class IpcError(RuntimeError):
    pass


class IpcProtocolError(IpcError):
    pass


def encode_frame(kind: int, payload: bytes) -> bytes:
    return struct.pack(">BI", kind, len(payload)) + payload


def encode_json(obj: dict[str, Any]) -> bytes:
    return encode_frame(FRAME_JSON, json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def encode_binary(payload: bytes) -> bytes:
    return encode_frame(FRAME_BIN, payload)


@dataclass
class IpcFrame:
    kind: int
    payload: bytes

    def json(self) -> dict[str, Any]:
        return json.loads(self.payload.decode("utf-8"))


async def read_frame(reader: asyncio.StreamReader) -> IpcFrame:
    try:
        header = await reader.readexactly(5)
    except asyncio.IncompleteReadError as exc:
        raise EOFError("ipc stream closed") from exc
    kind, length = struct.unpack(">BI", header)
    if kind not in (FRAME_JSON, FRAME_BIN):
        raise IpcProtocolError(f"неизвестный тип фрейма {kind}")
    limit = MAX_JSON if kind == FRAME_JSON else MAX_BIN
    if length > limit:
        raise IpcProtocolError(f"фрейм {kind} слишком большой: {length} > {limit}")
    try:
        payload = await reader.readexactly(length)
    except asyncio.IncompleteReadError as exc:
        raise EOFError("ipc stream closed mid-frame") from exc
    return IpcFrame(kind=kind, payload=payload)


class IpcConnection:
    """Одно соединение по фреймовому протоколу IPC v1."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.reader = reader
        self.writer = writer
        self._write_lock = asyncio.Lock()

    async def send_json(self, obj: dict[str, Any]) -> None:
        await self._write(encode_json(obj))

    async def send_binary(self, payload: bytes) -> None:
        await self._write(encode_binary(payload))

    async def _write(self, data: bytes) -> None:
        async with self._write_lock:
            self.writer.write(data)
            await self.writer.drain()

    async def recv(self) -> IpcFrame:
        return await read_frame(self.reader)

    async def recv_json(self) -> dict[str, Any]:
        frame = await self.recv()
        if frame.kind != FRAME_JSON:
            raise IpcProtocolError("ожидался JSON-фрейм")
        return frame.json()

    async def handshake_server(self) -> dict[str, Any]:
        msg = await self.recv_json()
        if msg.get("type") != "hello" or msg.get("protocol") != PROTOCOL_VERSION:
            await self.send_json({"type": "error", "code": "bad_handshake", "message": "ожидался hello protocol=1"})
            raise IpcProtocolError(f"плохой handshake: {msg}")
        ack = {"type": "hello_ack", "protocol": PROTOCOL_VERSION, "capabilities": ["asr", "ha", "tts", "ipc"]}
        await self.send_json(ack)
        return ack

    async def handshake_client(self, timeout: float = 5.0) -> dict[str, Any]:
        await self.send_json({"type": "hello", "protocol": PROTOCOL_VERSION, "role": "gateway"})
        ack = await asyncio.wait_for(self.recv_json(), timeout=timeout)
        if ack.get("type") != "hello_ack" or ack.get("protocol") != PROTOCOL_VERSION:
            raise IpcProtocolError(f"плохой hello_ack: {ack}")
        return ack

    async def close(self) -> None:
        try:
            self.writer.close()
            await self.writer.wait_closed()
        except Exception:
            pass


class IpcServer:
    """Unix-socket IPC-сервер (сторона giga-edge-host)."""

    def __init__(
        self,
        path: str | Path,
        *,
        on_client: Callable[[IpcConnection], Awaitable[None]] | None = None,
    ):
        self.path = Path(path)
        self._on_client = on_client
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            self.path.unlink()
        self._server = await asyncio.start_unix_server(self._handle, path=str(self.path))
        try:
            self.path.chmod(0o660)
        except OSError:
            pass

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        conn = IpcConnection(reader, writer)
        try:
            await conn.handshake_server()
            if self._on_client is not None:
                await self._on_client(conn)
        except (EOFError, ConnectionError):
            pass
        except Exception as exc:
            log.warning("ipc server client error: %s", exc)
        finally:
            await conn.close()

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass


async def connect_unix(path: str | Path, *, timeout: float = 5.0) -> IpcConnection:
    reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(str(path)), timeout=timeout)
    return IpcConnection(reader, writer)
