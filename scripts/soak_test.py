#!/usr/bin/env python3
"""10-минутный soak-прогон WS v1: gateway (mock host) + тест-клиент.

Запускает gateway и ws_test_client в реальном времени, снимает /metrics и CPU/RSS
gateway-процесса, проверяет отсутствие потерь/дропов ребуфера и завершает оба процесса.

Пример:
  python scripts/soak_test.py --duration 600 --out data/soak.json
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _http_get(url: str, timeout: float = 2.0) -> tuple[int, str]:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8")


def _proc_cpu_seconds(pid: int) -> float:
    fields = Path(f"/proc/{pid}/stat").read_text().split()
    # utime=14, stime=15 (1-based поля 14/15)
    ticks = int(fields[13]) + int(fields[14])
    return ticks / os.sysconf("SC_CLK_TCK")


def _proc_rss_mb(pid: int) -> float:
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) / 1024.0
    return 0.0


def _parse_metrics(text: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.rsplit(" ", 1)
        if len(parts) == 2:
            try:
                out[parts[0]] = float(parts[1])
            except ValueError:
                pass
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="WS v1 soak test")
    ap.add_argument("--duration", type=float, default=600.0, help="секунд реального времени")
    ap.add_argument("--wav", default="tests/data/tone_440_1s.wav")
    ap.add_argument("--port", type=int, default=18765)
    ap.add_argument("--health-port", type=int, default=18080)
    ap.add_argument("--token", default="soak-token")
    ap.add_argument("--sample-s", type=float, default=5.0)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    tmp = tempfile.TemporaryDirectory(prefix="voice-soak-")
    env = os.environ.copy()
    env.update(
        {
            "WS_TOKEN": args.token,
            "WS_HOST": "127.0.0.1",
            "WS_PORT": str(args.port),
            "HEALTH_HOST": "127.0.0.1",
            "HEALTH_PORT": str(args.health_port),
            "GIGAEDGE_HOST_MODE": "mock",
            "DATA_DIR": tmp.name,
            "LOG_LEVEL": "WARNING",
        }
    )
    gw_log = Path(tmp.name) / "gateway.log"
    gw = subprocess.Popen(
        [sys.executable, "-m", "server.app"],
        cwd=str(ROOT),
        env=env,
        stdout=gw_log.open("w"),
        stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{args.health_port}"
    try:
        ready = False
        for _ in range(100):
            if gw.poll() is not None:
                raise RuntimeError("gateway завершился при старте:\n" + gw_log.read_text()[-2000:])
            try:
                code, _ = _http_get(base + "/ready")
                if code == 200:
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(0.1)
        if not ready:
            raise RuntimeError("gateway не стал ready за 10 с")

        _, metrics_before_text = _http_get(base + "/metrics")
        before = _parse_metrics(metrics_before_text)
        cpu0 = _proc_cpu_seconds(gw.pid)
        t0 = time.monotonic()
        max_rss = 0.0
        samples = 0

        client = subprocess.Popen(
            [
                sys.executable,
                "scripts/ws_test_client.py",
                "--url",
                f"ws://127.0.0.1:{args.port}/ws",
                "--token",
                args.token,
                "--wav",
                args.wav,
                "--duration",
                str(args.duration),
            ],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        while client.poll() is None:
            max_rss = max(max_rss, _proc_rss_mb(gw.pid))
            samples += 1
            time.sleep(args.sample_s)
        out, _ = client.communicate(timeout=10)
        elapsed = time.monotonic() - t0
        cpu = _proc_cpu_seconds(gw.pid) - cpu0
        max_rss = max(max_rss, _proc_rss_mb(gw.pid))
        _, metrics_after_text = _http_get(base + "/metrics")
        after = _parse_metrics(metrics_after_text)

        client_json = None
        for line in reversed(out.strip().splitlines()):
            try:
                client_json = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
        delta = {k: after.get(k, 0.0) - before.get(k, 0.0) for k in sorted(after)}
        expected_ticks = round(args.duration / 0.05)
        frames_sent = int((client_json or {}).get("frames_sent", 0))
        ticks_sent = int(delta.get("voice_gateway_audio_ticks_sent_total", 0))
        overruns = int(after.get("voice_gateway_rebuffer_overruns", 0))
        underruns = int(after.get("voice_gateway_rebuffer_underruns", 0))
        dropped = int(after.get("voice_gateway_rebuffer_dropped_samples", 0))
        result = {
            "ok": client.returncode == 0
            and bool((client_json or {}).get("ok"))
            and frames_sent >= expected_ticks - 2
            and ticks_sent >= expected_ticks - 2
            and overruns == 0
            and underruns == 0
            and dropped == 0,
            "duration_s": round(elapsed, 2),
            "client": client_json,
            "client_returncode": client.returncode,
            "expected_ticks": expected_ticks,
            "gateway_audio_ticks_sent": ticks_sent,
            "rebuffer": {
                "overrun": overruns,
                "underrun": underruns,
                "dropped_samples": dropped,
                "buffered_samples": int(after.get("voice_gateway_rebuffer_buffered_samples", 0)),
            },
            "gateway_cpu_seconds": round(cpu, 3),
            "gateway_cpu_percent_one_core": round(100.0 * cpu / max(elapsed, 0.001), 2),
            "gateway_max_rss_mb": round(max_rss, 1),
            "samples": samples,
            "metrics_delta": delta,
        }
        text = json.dumps(result, ensure_ascii=False, indent=2)
        print(text)
        if args.out:
            out_path = Path(args.out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(text + "\n", encoding="utf-8")
        return 0 if result["ok"] else 2
    finally:
        if gw.poll() is None:
            gw.send_signal(signal.SIGTERM)
            try:
                gw.wait(timeout=10)
            except subprocess.TimeoutExpired:
                gw.kill()
                gw.wait(timeout=5)
        tmp.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
