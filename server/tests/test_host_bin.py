from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from server.adapters.ipc import IpcProtocolError, connect_unix
from server.adapters.ipc_host import GigaEdgeIpcHost

ROOT = Path(__file__).resolve().parents[2]
HOST_SRC = ROOT / "giga-edge-host" / "src" / "main.cpp"


@pytest.fixture
def host_binary(tmp_path):
    gxx = shutil.which("g++")
    if not gxx or not HOST_SRC.is_file():
        pytest.skip("g++ или исходники giga-edge-host недоступны")
    out = tmp_path / "giga-edge-host"
    subprocess.run(
        [gxx, "-std=c++17", "-O2", "-pthread", "-o", str(out), str(HOST_SRC)],
        check=True,
        capture_output=True,
        text=True,
    )
    return out


async def wait_for(pred, timeout=3.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if pred():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("условие не выполнено за таймаут")


async def start_host(binary: Path, socket_path: Path):
    proc = subprocess.Popen(
        [str(binary), "--socket", str(socket_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    await wait_for(lambda: socket_path.exists(), timeout=3.0)
    return proc


async def test_cpp_host_ipc_text_tts_audio(host_binary, tmp_path):
    sock = tmp_path / "gigaedge.sock"
    proc = await start_host(host_binary, sock)
    host = GigaEdgeIpcHost(str(sock), reconnect_delay_s=0.1)
    results: list[dict] = []
    tts_starts: list[dict] = []
    tts_chunks: list[tuple[str, np.ndarray, bool]] = []
    tts_ends: list[str] = []
    query_texts: list[tuple[str, str]] = []
    session_events: list[tuple[str, str]] = []

    async def on_result(msg):
        results.append(msg)

    async def on_start(msg):
        tts_starts.append(msg)

    async def on_chunk(rid, arr, is_last):
        tts_chunks.append((rid, arr.copy(), is_last))

    async def on_end(rid):
        tts_ends.append(rid)

    async def on_query(text, sid):
        query_texts.append((text, sid))

    async def on_event(event, sid):
        session_events.append((event, sid))

    host.on_assistant_result = on_result
    host.on_tts_start = on_start
    host.on_tts_chunk = on_chunk
    host.on_tts_end = on_end
    host.on_query_text = on_query
    host.on_session_event = on_event
    await host.start()
    try:
        await wait_for(lambda: host.connected)
        await host.text_request("ha-1", "включи свет в спальне")
        await wait_for(lambda: len(results) == 1)
        assert results[0]["id"] == "ha-1"
        assert results[0]["text"] == "Готово: включи свет в спальне"
        assert results[0]["tool_called"] is True and results[0]["unknown_function"] is False

        await host.text_request("ha-2", "неизвестная команда")
        await wait_for(lambda: len(results) == 2)
        assert results[1]["unknown_function"] is True
        assert results[1]["tool_called"] is False

        await host.tts_request("r-1", "Привет")
        await wait_for(lambda: len(tts_ends) == 1)
        assert tts_starts and tts_starts[0]["sample_rate"] == 24000
        assert len(tts_chunks) == 4
        assert all(rid == "r-1" and arr.dtype == np.float32 and arr.shape == (1600,) for rid, arr, _ in tts_chunks)
        assert [last for _, _, last in tts_chunks] == [False, False, False, True]
        assert tts_ends == ["r-1"]

        # Аудио-поток: 1 с ненулевого сигнала → standin ASR отдаёт query_text и события сессии.
        await host.audio_start(rate=16000, channels=1, format="f32le", tick_ms=50)
        for seq in range(12):
            tick = np.full(800, 0.2, dtype=np.float32)
            await host.audio_chunk(tick, seq)
            await asyncio.sleep(0.005)
        await wait_for(lambda: len(query_texts) == 1)
        assert query_texts[0] == ("пауза", "s1")
        assert session_events == [("STARTED", "s1"), ("REPLY", "s1")]
        await host.voice_played()
        await host.audio_stop()
    finally:
        await host.stop()
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()


async def test_cpp_host_bad_handshake(host_binary, tmp_path):
    sock = tmp_path / "gigaedge.sock"
    proc = await start_host(host_binary, sock)
    try:
        conn = await connect_unix(sock)
        await conn.send_json({"type": "hello", "protocol": 99, "role": "gateway"})
        reply = await conn.recv_json()
        assert reply["type"] == "error" and reply["code"] == "bad_handshake"
        await conn.close()
    finally:
        proc.terminate()
        proc.wait(timeout=3)


async def test_cpp_host_reconnect_after_restart(host_binary, tmp_path):
    sock = tmp_path / "gigaedge.sock"
    proc = await start_host(host_binary, sock)
    host = GigaEdgeIpcHost(str(sock), reconnect_delay_s=0.1)
    await host.start()
    try:
        await wait_for(lambda: host.connected)
        proc.terminate()
        proc.wait(timeout=3)
        await wait_for(lambda: not host.connected, timeout=3.0)
        proc = await start_host(host_binary, sock)
        await wait_for(lambda: host.connected, timeout=3.0)
        results = []
        host.on_assistant_result = lambda msg: _append(results, msg)
        await host.text_request("ha-r", "тест")
        await wait_for(lambda: results and results[0]["id"] == "ha-r")
    finally:
        await host.stop()
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=3)


async def _append(lst, item):
    lst.append(item)


async def test_cpp_host_cancel_suppresses_tts(host_binary, tmp_path):
    sock = tmp_path / "gigaedge.sock"
    proc = await start_host(host_binary, sock)
    host = GigaEdgeIpcHost(str(sock), reconnect_delay_s=0.1)
    starts, chunks, ends = [], [], []
    host.on_tts_start = lambda msg: _append(starts, msg)
    host.on_tts_chunk = lambda rid, samples, is_last: _append(chunks, (rid, len(samples), is_last))
    host.on_tts_end = lambda rid: _append(ends, rid)
    await host.start()
    try:
        await wait_for(lambda: host.connected)
        await host.cancel("tts-cancelled")
        await asyncio.sleep(0.05)
        await host.tts_request("tts-cancelled", "Привет")
        await asyncio.sleep(0.2)
        assert chunks == []
        assert ends == []
    finally:
        await host.stop()
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=3)
