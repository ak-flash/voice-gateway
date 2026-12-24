import asyncio
import struct

import pytest

from server.adapters.ipc_host import GigaEdgeIpcHost
from server.adapters.ipc import (
    FRAME_JSON,
    IpcProtocolError,
    IpcServer,
    connect_unix,
    encode_json,
    read_frame,
)


async def test_ipc_handshake_json_binary(tmp_path):
    path = tmp_path / "host.sock"
    received = []

    async def on_client(conn):
        while True:
            frame = await conn.recv()
            if frame.kind == FRAME_JSON:
                msg = frame.json()
                received.append(msg)
                if msg.get("type") == "ping":
                    await conn.send_json({"type": "pong", "n": msg.get("n")})
            else:
                await conn.send_binary(b"ack:" + frame.payload)

    srv = IpcServer(path, on_client=on_client)
    await srv.start()
    try:
        conn = await connect_unix(path)
        ack = await conn.handshake_client()
        assert ack["type"] == "hello_ack" and ack["protocol"] == 1
        await conn.send_json({"type": "ping", "n": 3})
        msg = await conn.recv_json()
        assert msg == {"type": "pong", "n": 3}
        await conn.send_binary(b"pcm123")
        frame = await conn.recv()
        assert frame.kind == 2 and frame.payload == b"ack:pcm123"
        await conn.close()
    finally:
        await srv.stop()


async def test_ipc_bad_handshake_gets_error(tmp_path):
    path = tmp_path / "host.sock"

    async def on_client(conn):
        await conn.recv()

    srv = IpcServer(path, on_client=on_client)
    await srv.start()
    try:
        conn = await connect_unix(path)
        await conn.send_json({"type": "hello", "protocol": 99})
        reply = await conn.recv_json()
        assert reply["type"] == "error" and reply["code"] == "bad_handshake"
        await conn.close()
    finally:
        await srv.stop()


async def test_read_frame_rejects_oversize():
    reader = asyncio.StreamReader()
    reader.feed_data(struct.pack(">BI", FRAME_JSON, 64 * 1024 + 1))
    with pytest.raises(IpcProtocolError):
        await read_frame(reader)


async def test_read_frame_unknown_kind():
    reader = asyncio.StreamReader()
    reader.feed_data(struct.pack(">BI", 9, 1) + b"x")
    with pytest.raises(IpcProtocolError):
        await read_frame(reader)


async def test_socket_permissions(tmp_path):
    path = tmp_path / "host.sock"
    srv = IpcServer(path)
    await srv.start()
    try:
        assert path.exists()
        mode = path.stat().st_mode & 0o777
        assert mode & 0o660 == 0o660
    finally:
        await srv.stop()
    assert not path.exists()


async def test_ipc_host_dispatches_model_error(tmp_path):
    path = tmp_path / "host.sock"

    async def on_client(conn):
        await conn.send_json({"type": "error", "code": "model_not_loaded", "message": "GigaAM missing"})
        await asyncio.sleep(0.5)

    srv = IpcServer(path, on_client=on_client)
    await srv.start()
    host = GigaEdgeIpcHost(str(path), reconnect_delay_s=0.1)
    errors = []
    host.on_error = lambda msg: _append(errors, msg)
    await host.start()
    try:
        for _ in range(100):
            if errors:
                break
            await asyncio.sleep(0.02)
        assert errors and errors[0]["code"] == "model_not_loaded"
        assert host.connected is True
    finally:
        await host.stop()
        await srv.stop()


async def test_ipc_handshake_timeout(tmp_path):
    path = tmp_path / "host.sock"

    async def silent(reader, writer):
        await asyncio.sleep(0.5)
        writer.close()

    srv = await asyncio.start_unix_server(silent, path=str(path))
    try:
        conn = await connect_unix(path)
        with pytest.raises(asyncio.TimeoutError):
            await conn.handshake_client(timeout=0.05)
        await conn.close()
    finally:
        srv.close()
        await srv.wait_closed()


async def _append(lst, item):
    lst.append(item)
