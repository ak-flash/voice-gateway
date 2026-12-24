#!/usr/bin/env python3
"""Тестовый WS-клиент протокола v1 для voice-gateway.

Примеры:
  python scripts/ws_test_client.py --url ws://127.0.0.1:8765/ws --token test \\
      --wav tests/data/tone_440_1s.wav --duration 10
  python scripts/ws_test_client.py ... --speed 20          # ускоренный прогон
  python scripts/ws_test_client.py ... --bad-token         # ожидается 401
  python scripts/ws_test_client.py ... --second-client     # ожидается 409
  python scripts/ws_test_client.py ... --huge-frame        # ожидается close 1009
  python scripts/ws_test_client.py ... --bad-frame         # ожидается error/close 1002
  python scripts/ws_test_client.py ... --text "пауза"      # текстовая команда
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import wave
from pathlib import Path

import aiohttp
from aiohttp import WSMsgType
from aiohttp.client_exceptions import WSServerHandshakeError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.pipeline.frames import FRAME_MIC, build_ws_binary  # noqa: E402
from server.pipeline.rebuffer import TICK_SAMPLES  # noqa: E402

TICK_MS = 50


def load_wav_pcm(path: Path) -> bytes:
    with wave.open(str(path), "rb") as w:
        if w.getnchannels() != 1 or w.getsampwidth() != 2 or w.getframerate() != 16000:
            raise SystemExit(f"{path}: нужен WAV 16 кГц моно PCM16")
        pcm = w.readframes(w.getnframes())
    frame_bytes = TICK_SAMPLES * 2
    if len(pcm) % frame_bytes:
        pcm += b"\x00" * (frame_bytes - len(pcm) % frame_bytes)
    return pcm


class Stats:
    def __init__(self) -> None:
        self.frames_sent = 0
        self.bytes_sent = 0
        self.text_msgs = 0
        self.voice_bytes = 0
        self.music_bytes = 0
        self.session_id = ""
        self.hello_ack = False


async def recv_some(ws, stats: Stats, duration: float = 0.0) -> None:
    """Читает входящие сообщения duration секунд (0 = один неблокирующий опрос)."""
    loop = asyncio.get_running_loop()
    end = loop.time() + duration
    while True:
        if duration <= 0:
            timeout = 0.001
        else:
            timeout = min(0.05, end - loop.time())
            if timeout <= 0:
                return
        try:
            msg = await asyncio.wait_for(ws.receive(), timeout=timeout)
        except asyncio.TimeoutError:
            if duration <= 0 or loop.time() >= end:
                return
            continue
        if msg.type == WSMsgType.BINARY:
            if len(msg.data) > 1:
                tag = msg.data[0]
                if tag == 0x02:
                    stats.voice_bytes += len(msg.data) - 1
                elif tag == 0x03:
                    stats.music_bytes += len(msg.data) - 1
        elif msg.type == WSMsgType.TEXT:
            stats.text_msgs += 1
            try:
                obj = json.loads(msg.data)
            except json.JSONDecodeError:
                return
            if obj.get("type") == "hello_ack":
                stats.hello_ack = True
                stats.session_id = obj.get("session_id", "")
        elif msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR):
            return


async def connect(url: str, token: str, timeout: float = 5.0):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    session = aiohttp.ClientSession()
    ws = await session.ws_connect(url, headers=headers)
    return session, ws


async def mode_bad_token(url: str, token: str) -> int:
    try:
        session, ws = await connect(url, token)
        await ws.close()
        await session.close()
        print("FAIL: подключение с неверным токеном принято")
        return 1
    except WSServerHandshakeError as exc:
        ok = exc.status in (401, 403)
        print(json.dumps({"mode": "bad-token", "status": exc.status, "ok": ok}))
        return 0 if ok else 1


async def mode_second_client(url: str, token: str) -> int:
    s1, ws1 = await connect(url, token)
    try:
        await recv_some(ws1, Stats(), 0.2)
        try:
            s2, ws2 = await connect(url, token)
            await ws2.close()
            await s2.close()
            print("FAIL: второй клиент получил доступ")
            return 1
        except WSServerHandshakeError as exc:
            ok = exc.status == 409
            print(json.dumps({"mode": "second-client", "status": exc.status, "ok": ok}))
            return 0 if ok else 1
    finally:
        await ws1.close()
        await s1.close()


async def mode_huge_frame(url: str, token: str) -> int:
    s, ws = await connect(url, token)
    try:
        await recv_some(ws, Stats(), 0.2)
        await ws.send_bytes(bytes([FRAME_MIC]) + b"\x00" * 70_000)
        msg = await asyncio.wait_for(ws.receive(), timeout=3)
        close_code = None
        while True:
            if msg.type == WSMsgType.CLOSE:
                close_code = msg.data
                break
            if msg.type == WSMsgType.CLOSED:
                break
            if msg.type == WSMsgType.TEXT:
                obj = json.loads(msg.data)
                if obj.get("type") == "error" and obj.get("code") == "frame_too_large":
                    pass
            msg = await asyncio.wait_for(ws.receive(), timeout=3)
        ok = close_code == 1009
        print(json.dumps({"mode": "huge-frame", "close_code": close_code, "ok": ok}))
        return 0 if ok else 1
    finally:
        await ws.close()
        await s.close()


async def mode_bad_frame(url: str, token: str) -> int:
    s, ws = await connect(url, token)
    try:
        await recv_some(ws, Stats(), 0.2)
        await ws.send_bytes(bytes([FRAME_MIC]) + b"\x00" * 100)
        msg = await asyncio.wait_for(ws.receive(), timeout=3)
        error_code = None
        close_code = None
        while True:
            if msg.type == WSMsgType.TEXT:
                obj = json.loads(msg.data)
                if obj.get("type") == "error":
                    error_code = obj.get("code")
            elif msg.type == WSMsgType.CLOSE:
                close_code = msg.data
            elif msg.type == WSMsgType.CLOSED:
                break
            msg = await asyncio.wait_for(ws.receive(), timeout=3)
        ok = error_code == "bad_frame_size" and close_code == 1002
        print(json.dumps({"mode": "bad-frame", "error": error_code, "close_code": close_code, "ok": ok}))
        return 0 if ok else 1
    finally:
        await ws.close()
        await s.close()


async def stream_audio(
    ws,
    session,
    stats: Stats,
    pcm: bytes,
    duration_s: float,
    speed: float,
    disconnect_after: float,
    url: str,
    token: str,
    seq_start: int = 1,
) -> tuple[int, object, object, float]:
    """Шлёт кадры 50 мс; возвращает (seq, session, ws, elapsed)."""
    frame_bytes = TICK_SAMPLES * 2
    frames = [pcm[i : i + frame_bytes] for i in range(0, len(pcm), frame_bytes)]
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    seq = seq_start
    total_frames = int(duration_s * 1000 / TICK_MS) if duration_s > 0 else len(frames)
    reconnected = False
    elapsed = 0.0
    for i in range(total_frames):
        pos = i % len(frames)
        payload = frames[pos]
        ts_ms = int((loop.time() - t0) * 1000)
        pkt = build_ws_binary(FRAME_MIC, payload, seq=seq, ts_ms=ts_ms)
        try:
            await ws.send_bytes(pkt)
        except Exception:
            break
        stats.frames_sent += 1
        stats.bytes_sent += len(pkt)
        seq += 1
        # читаем входящие, не блокируясь
        await recv_some(ws, stats, 0.0)
        if disconnect_after > 0 and not reconnected and (loop.time() - t0) >= disconnect_after:
            reconnected = True
            old_sid = stats.session_id
            await ws.close()
            old_session = session
            await old_session.close()
            await asyncio.sleep(0.3)
            session, ws = await connect(url, token)
            await recv_some(ws, stats, 0.2)
            if old_sid and stats.session_id != old_sid:
                print(f"WARN: session_id изменился после reconnect: {old_sid} -> {stats.session_id}")
        target = t0 + (i + 1) * (TICK_MS / 1000.0) / speed
        now = loop.time()
        if target > now:
            await asyncio.sleep(target - now)
    elapsed = loop.time() - t0
    return seq, session, ws, elapsed


async def run_client(args) -> int:
    if args.bad_token:
        return await mode_bad_token(args.url, args.token + "-wrong")
    if args.second_client:
        return await mode_second_client(args.url, args.token)
    if args.huge_frame:
        return await mode_huge_frame(args.url, args.token)
    if args.bad_frame:
        return await mode_bad_frame(args.url, args.token)

    wav_path = Path(args.wav)
    if not wav_path.is_absolute():
        wav_path = ROOT / wav_path
    pcm = load_wav_pcm(wav_path)
    session, ws = await connect(args.url, args.token)
    stats = Stats()
    try:
        await recv_some(ws, stats, 0.3)
        hello = {
            "type": "hello",
            "protocol": 1,
            "device": args.device,
            "rate": 16000,
            "channels": 1,
            "frame_ms": 50,
        }
        await ws.send_json(hello)
        await recv_some(ws, stats, 0.2)
        if args.text:
            await ws.send_json({"type": "text", "text": args.text})
            await recv_some(ws, stats, 2.0)
            print(json.dumps({
                "mode": "text",
                "session_id": stats.session_id,
                "hello_ack": stats.hello_ack,
                "text_msgs": stats.text_msgs,
            }, ensure_ascii=False))
            return 0
        seq, session, ws, elapsed = await stream_audio(
            ws, session, stats, pcm, args.duration, args.speed, args.disconnect_after,
            args.url, args.token,
        )
        await recv_some(ws, stats, 0.5)
        # heartbeat
        await ws.send_json({"type": "heartbeat", "seq": int(time.time() * 1000)})
        await recv_some(ws, stats, 0.2)
        print(json.dumps({
            "mode": "stream",
            "ok": stats.hello_ack,
            "session_id": stats.session_id,
            "frames_sent": stats.frames_sent,
            "bytes_sent": stats.bytes_sent,
            "duration_s": round(elapsed, 2),
            "speed": args.speed,
            "text_msgs": stats.text_msgs,
            "voice_bytes": stats.voice_bytes,
            "music_bytes": stats.music_bytes,
        }, ensure_ascii=False))
        return 0 if stats.hello_ack else 1
    finally:
        await ws.close()
        await session.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="WS v1 test client для voice-gateway")
    ap.add_argument("--url", default="ws://127.0.0.1:8765/ws")
    ap.add_argument("--token", default="change-me")
    ap.add_argument("--wav", default="tests/data/tone_440_1s.wav")
    ap.add_argument("--duration", type=float, default=5.0, help="секунд аудио (0 = один проход WAV)")
    ap.add_argument("--speed", type=float, default=1.0, help="ускорение (1.0 = реальное время)")
    ap.add_argument("--device", default="ws-test-client")
    ap.add_argument("--disconnect-after", type=float, default=0.0)
    ap.add_argument("--text", default="", help="отправить текстовую команду вместо аудио")
    ap.add_argument("--bad-token", action="store_true")
    ap.add_argument("--second-client", action="store_true")
    ap.add_argument("--huge-frame", action="store_true")
    ap.add_argument("--bad-frame", action="store_true")
    args = ap.parse_args()
    if args.speed <= 0:
        ap.error("--speed должен быть > 0")
    return asyncio.run(run_client(args))


if __name__ == "__main__":
    raise SystemExit(main())
