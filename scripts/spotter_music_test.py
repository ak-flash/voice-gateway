#!/usr/bin/env python3
"""Проверка ложных срабатываний spotter на музыке/радио (2.2.7).

Подаёт PCM 16 кГц моно s16le в `giga-edge-host --sdk` тиками по 50 мс и считает
`session_event STARTED` (wake word) без wake word в аудио. В конце подаёт
положительный контроль — синтезированную фразу «Гига Ёж, ...» — чтобы убедиться,
что тракт не умер за время прогона.

Пример:
  ffmpeg -t 600 -i https://ice1.somafm.com/groovesalad-128-mp3 \
      -ar 16000 -ac 1 -f s16le /tmp/music.pcm -y
  python scripts/spotter_music_test.py --host build/host-sdk/giga-edge-host \
      --models /path/to/models --music /tmp/music.pcm --seconds 600

Аудио — это именно то, что слышит микрофон в тесте; для оценки акустического эха
нужен отдельный прогон с AEC и реальной колонкой.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.adapters.ipc import FRAME_BIN, FRAME_JSON, connect_unix  # noqa: E402

SAMPLE_RATE = 16000
CHUNK_SAMPLES = 800  # 50 мс


def resample_24k_to_16k(samples: np.ndarray) -> np.ndarray:
    x = np.asarray(samples, dtype=np.float32)
    n = int(round(len(x) * SAMPLE_RATE / 24000))
    return np.interp(np.arange(n) * (24000 / SAMPLE_RATE), np.arange(len(x)), x).astype(np.float32)


async def synth(conn, text: str, voice: str) -> np.ndarray:
    await conn.send_json({"type": "tts_request", "id": "control", "text": text, "voice": voice})
    chunks: list[np.ndarray] = []
    while True:
        frame = await asyncio.wait_for(conn.recv(), timeout=60)
        if frame.kind == FRAME_BIN:
            chunks.append(np.frombuffer(frame.payload, dtype="<f4").copy())
            continue
        msg = frame.json()
        if msg.get("type") == "tts_audio":
            frame = await asyncio.wait_for(conn.recv(), timeout=10)
            chunks.append(np.frombuffer(frame.payload, dtype="<f4").copy())
        elif msg.get("type") == "tts_end":
            break
        elif msg.get("type") == "error":
            raise RuntimeError(msg)
    return resample_24k_to_16k(np.concatenate(chunks))


async def stream(conn, samples: np.ndarray, speed: float, on_event) -> float:
    pad = (-len(samples)) % CHUNK_SAMPLES
    if pad:
        samples = np.concatenate([samples, np.zeros(pad, dtype=np.float32)])
    await conn.send_json(
        {"type": "audio_start", "rate": SAMPLE_RATE, "channels": 1, "format": "f32le", "tick_ms": 50}
    )
    started = time.monotonic()
    for i in range(len(samples) // CHUNK_SAMPLES):
        await conn.send_json({"type": "audio_chunk", "seq": i, "samples": CHUNK_SAMPLES})
        await conn.send_binary(samples[i * CHUNK_SAMPLES : (i + 1) * CHUNK_SAMPLES].tobytes())
        try:
            while True:
                frame = await asyncio.wait_for(conn.recv(), timeout=0.0005)
                if frame.kind == FRAME_JSON:
                    on_event(frame.json())
        except asyncio.TimeoutError:
            pass
        # speed=1 — реальный темп; speed=2 сокращает wall-time, но аудио остаётся 10 мин.
        await asyncio.sleep(0.05 / speed)
    await conn.send_json({"type": "audio_stop"})
    end = time.monotonic() + 2.0
    while time.monotonic() < end:
        try:
            frame = await asyncio.wait_for(conn.recv(), timeout=max(0.01, end - time.monotonic()))
        except asyncio.TimeoutError:
            break
        if frame.kind == FRAME_JSON:
            on_event(frame.json())
    return time.monotonic() - started


async def main() -> int:
    ap = argparse.ArgumentParser(description="spotter false-wake test on music/radio")
    ap.add_argument("--host", default="build/host-sdk/giga-edge-host")
    ap.add_argument("--models", required=True, help="каталог моделей с оверлеем")
    ap.add_argument("--music", required=True, help="PCM 16 кГц моно s16le без wake word")
    ap.add_argument("--seconds", type=float, default=600.0, help="длительность музыки")
    ap.add_argument("--speed", type=float, default=1.0, help="1.0 — реальный темп")
    ap.add_argument("--socket", default="/tmp/voice-gateway-spotter-music.sock")
    ap.add_argument("--voice", default="voice_2")
    ap.add_argument("--control-text", default="Гига Ёж, включи свет в спальне.")
    args = ap.parse_args()

    raw = Path(args.music).read_bytes()
    music = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    need = int(args.seconds * SAMPLE_RATE)
    music = np.tile(music, int(np.ceil(need / max(len(music), 1))))[:need]
    sock = Path(args.socket)
    sock.unlink(missing_ok=True)
    env = dict(
        os.environ,
        NO_PROXY="127.0.0.1,localhost",
        no_proxy="127.0.0.1,localhost",
    )
    host = subprocess.Popen(
        [args.host, "--sdk", "--models", args.models, "--socket", str(sock)],
        stdout=open(sock.with_name(sock.name + ".log"), "w"),
        stderr=subprocess.STDOUT,
        env=env,
        cwd=str(ROOT),
    )
    try:
        for _ in range(1000):
            if sock.exists():
                break
            await asyncio.sleep(0.05)
        conn = await connect_unix(sock, timeout=10)
        ack = await conn.handshake_client(timeout=10)
        print("ACK", ack["version"], ack["capabilities"], flush=True)
        control = await synth(conn, args.control_text, args.voice)
        counts = {"started": 0, "query_text": 0}
        events: list[dict] = []

        def on_event(msg: dict) -> None:
            events.append(msg)
            if msg.get("type") == "session_event" and msg.get("event") == "STARTED":
                counts["started"] += 1
            if msg.get("type") == "query_text":
                counts["query_text"] += 1

        wall = await stream(conn, music, args.speed, on_event)
        music_result = {"phase": "music", "audio_s": round(len(music) / SAMPLE_RATE, 1),
                        "wall_s": round(wall, 1), "speed": args.speed, **counts}
        print(json.dumps(music_result, ensure_ascii=False), flush=True)
        await asyncio.sleep(1.0)
        counts.update(started=0, query_text=0)
        events.clear()
        control_audio = np.concatenate([
            np.zeros(int(SAMPLE_RATE * 0.3), dtype=np.float32),
            control,
            np.zeros(int(SAMPLE_RATE * 2.0), dtype=np.float32),
        ])
        await stream(conn, control_audio, 1.0, on_event)
        control_result = {
            "phase": "positive_control",
            **counts,
            "events": [
                m.get("type") + (":" + str(m.get("event")) if m.get("event") else "")
                for m in events
            ],
        }
        print(json.dumps(control_result, ensure_ascii=False), flush=True)
        await conn.close()
        return 0 if control_result["started"] == 1 and control_result["query_text"] == 1 else 1
    finally:
        if host.poll() is None:
            host.terminate()
        try:
            host.wait(timeout=10)
        except subprocess.TimeoutExpired:
            host.kill()
        sock.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
