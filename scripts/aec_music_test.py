#!/usr/bin/env python3
"""Синтетический тест AEC3 + graph A при музыке (2.2.6).

Сценарий:
1. host-sdk синтезирует фразу «Гига Ёж, ...» (near-end речь).
2. Из музыки делается эхо: задержка 40 мс, заданный уровень.
3. mic = эхо + near-end + белый шум; `server/aec.py` обрабатывает 3ch (mic, mic, ref).
4. Очищенный поток подаётся в host как 50-мс тики; считаются `STARTED`/`query_text`.

По умолчанию `--near-gain 1.0`: near-end громче эха. При `--near-gain 0.6` AEC
ослабляет тихую речь и распознавание становится нестабильным — это ограничение
текущей настройки, а не замена реальному акустическому тесту.

Пример:
  python scripts/aec_music_test.py \
      --models /path/to/models --music /tmp/music-16k.pcm --seconds 20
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
from server.aec import EchoCanceller  # noqa: E402

SAMPLE_RATE = 16000
CHUNK_SAMPLES = 800  # 50 мс
AEC_STREAM_DELAY_MS = 40


def resample_24k_to_16k(samples: np.ndarray) -> np.ndarray:
    x = np.asarray(samples, dtype=np.float32)
    n = int(round(len(x) * SAMPLE_RATE / 24000))
    return np.interp(np.arange(n) * (24000 / SAMPLE_RATE), np.arange(len(x)), x).astype(np.float32)


async def synth(conn, text: str, voice: str) -> np.ndarray:
    await conn.send_json({"type": "tts_request", "id": "aec-control", "text": text, "voice": voice})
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


async def stream(conn, samples: np.ndarray, on_event) -> None:
    pad = (-len(samples)) % CHUNK_SAMPLES
    if pad:
        samples = np.concatenate([samples, np.zeros(pad, dtype=np.float32)])
    await conn.send_json(
        {"type": "audio_start", "rate": SAMPLE_RATE, "channels": 1, "format": "f32le", "tick_ms": 50}
    )
    for i in range(len(samples) // CHUNK_SAMPLES):
        await conn.send_json({"type": "audio_chunk", "seq": i, "samples": CHUNK_SAMPLES})
        await conn.send_binary(samples[i * CHUNK_SAMPLES : (i + 1) * CHUNK_SAMPLES].tobytes())
        try:
            while True:
                frame = await asyncio.wait_for(conn.recv(), timeout=0.001)
                if frame.kind == FRAME_JSON:
                    on_event(frame.json())
        except asyncio.TimeoutError:
            pass
        await asyncio.sleep(0.05)
    await conn.send_json({"type": "audio_stop"})
    end = time.monotonic() + 2.0
    while time.monotonic() < end:
        try:
            frame = await asyncio.wait_for(conn.recv(), timeout=max(0.01, end - time.monotonic()))
        except asyncio.TimeoutError:
            break
        if frame.kind == FRAME_JSON:
            on_event(frame.json())


def process_aec(mic: np.ndarray, ref: np.ndarray, gain: float) -> tuple[np.ndarray, EchoCanceller]:
    aec = EchoCanceller(stream_delay_ms=AEC_STREAM_DELAY_MS, use_dual_mic=True, output_gain=gain)
    out: list[np.ndarray] = []
    for start in range(0, len(mic) - CHUNK_SAMPLES + 1, CHUNK_SAMPLES):
        block = np.stack(
            [mic[start : start + CHUNK_SAMPLES], mic[start : start + CHUNK_SAMPLES], ref[start : start + CHUNK_SAMPLES]],
            axis=1,
        ).astype(np.int16)
        clean, _ref, _raw, _clean = aec.process_3ch_40ms(block.tobytes(), gain_override=gain)
        out.append(np.frombuffer(clean, dtype=np.int16).copy())
    return np.concatenate(out).astype(np.float32) / 32768.0, aec


async def main() -> int:
    ap = argparse.ArgumentParser(description="synthetic AEC + graph A test with music")
    ap.add_argument("--host", default="build/host-sdk/giga-edge-host")
    ap.add_argument("--models", required=True, help="каталог моделей с оверлеем")
    ap.add_argument("--music", required=True, help="PCM 16 кГц моно s16le без wake word")
    ap.add_argument("--seconds", type=float, default=20.0)
    ap.add_argument("--near-gain", type=float, default=1.0, help="уровень near-end речи относительно TTS")
    ap.add_argument("--echo-gain", type=float, default=0.5, help="уровень эха относительно музыки")
    ap.add_argument("--echo-delay-ms", type=int, default=40)
    ap.add_argument("--aec-gain", type=float, default=1.0, help="gain_override AEC (production: 11–12)")
    ap.add_argument("--voice", default="voice_2")
    ap.add_argument("--control-text", default="Гига Ёж, включи свет в спальне.")
    ap.add_argument("--expected", default="свет", help="подстрока, которая должна быть в распознанном тексте")
    ap.add_argument("--socket", default="/tmp/voice-gateway-aec-music.sock")
    args = ap.parse_args()

    raw = Path(args.music).read_bytes()
    music = np.frombuffer(raw, dtype="<i2").astype(np.float64)
    need = int(args.seconds * SAMPLE_RATE)
    music = np.tile(music, int(np.ceil(need / max(len(music), 1))))[:need]
    sock = Path(args.socket)
    sock.unlink(missing_ok=True)
    env = dict(os.environ, NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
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

        wake = await synth(conn, args.control_text, args.voice)
        start = SAMPLE_RATE * 5
        need = max(len(music), start + len(wake) + SAMPLE_RATE)
        music = np.concatenate([music, np.zeros(need - len(music))]) if len(music) < need else music
        near = np.zeros_like(music)
        near[start : start + len(wake)] = wake * 32768.0 * args.near_gain
        delay = int(SAMPLE_RATE * args.echo_delay_ms / 1000)
        echo = np.zeros_like(music)
        if delay:
            echo[delay:] = args.echo_gain * music[:-delay]
        else:
            echo[:] = args.echo_gain * music
        rng = np.random.default_rng(3)
        mic = echo + near + rng.normal(0, 10, len(music))

        clean, aec = process_aec(mic, music, args.aec_gain)
        sl = slice(start, start + len(wake))

        def rms(x: np.ndarray) -> float:
            return float(np.sqrt(np.mean(x.astype(np.float64) ** 2)))

        counts = {"started": 0, "query_text": 0}
        events: list[dict] = []

        def on_event(msg: dict) -> None:
            events.append(msg)
            if msg.get("type") == "session_event" and msg.get("event") == "STARTED":
                counts["started"] += 1
            if msg.get("type") == "query_text":
                counts["query_text"] += 1

        await stream(conn, clean, on_event)
        started = [m for m in events if m.get("type") == "session_event" and m.get("event") == "STARTED"]
        queries = [m.get("text", "") for m in events if m.get("type") == "query_text"]
        query_ok = any(args.expected.lower() in q.lower() for q in queries)
        result = {
            "seconds": args.seconds,
            "near_gain": args.near_gain,
            "echo_gain": args.echo_gain,
            "echo_delay_ms": args.echo_delay_ms,
            "aec_gain": args.aec_gain,
            "erle_db": aec.last_erle_db,
            "near_rms_in": round(rms(mic[sl]), 0),
            "near_rms_out": round(rms(clean[sl] * 32768.0), 0),
            "started": len(started),
            "query_text": queries,
            "query_ok": query_ok,
        }
        print(json.dumps(result, ensure_ascii=False), flush=True)
        await conn.close()
        return 0 if len(started) == 1 and query_ok else 1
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
