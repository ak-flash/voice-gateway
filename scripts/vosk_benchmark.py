#!/usr/bin/env python3
"""Бенчмарк Vosk ASR (baseline для сравнения с GigaAM v4).

Пример:
  python scripts/vosk_benchmark.py \\
      --model models/vosk-model-small-ru-0.22 \\
      --wav-dir tests/data --json

Метрики: длительность WAV, latency распознавания, RTF = elapsed / audio_s.
Для реальных замеров WER/Latency положите в каталог WAV 16 кГц моно PCM16
с фразами из tests/corpus/phrases.yaml (записи не коммитятся). Если рядом с WAV
лежит одноимённый .txt с эталонной фразой, считается WER.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.providers.asr_vosk import VoskUnavailableError, benchmark_wavs  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Vosk ASR benchmark (latency/RTF)")
    ap.add_argument("--model", default="models/vosk-model-small-ru-0.22", help="каталог модели Vosk")
    ap.add_argument("--wav", nargs="*", default=[], help="WAV-файлы 16 кГц моно PCM16")
    ap.add_argument("--wav-dir", default="", help="каталог с WAV (все *.wav)")
    ap.add_argument("--json", action="store_true", help="вывод JSON")
    args = ap.parse_args()

    paths: list[Path] = [Path(p) for p in args.wav]
    if args.wav_dir:
        paths.extend(sorted(Path(args.wav_dir).glob("*.wav")))
    if not paths:
        paths = sorted((ROOT / "tests" / "data").glob("*.wav"))
    if not paths:
        ap.error("не найдены WAV-файлы (--wav/--wav-dir)")
    for p in paths:
        if not p.is_file():
            ap.error(f"файл не найден: {p}")

    try:
        rows = benchmark_wavs(args.model, paths)
    except (VoskUnavailableError, FileNotFoundError) as exc:
        print(f"ошибка: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"ошибка WAV: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        for r in rows:
            wer = f" wer={r['wer']}" if "wer" in r else ""
            print(
                f"{Path(r['file']).name}: audio={r['audio_s']}s latency={r['latency_ms']}ms "
                f"rtf={r['rtf']}{wer} text={r['text']!r}" + (f" error={r['error']}" if r["error"] else "")
            )
        ok = [r for r in rows if not r["error"]]
        if ok:
            avg_rtf = sum(r["rtf"] for r in ok) / len(ok)
            line = f"files={len(rows)} ok={len(ok)} avg_rtf={avg_rtf:.3f}"
            wers = [r["wer"] for r in ok if "wer" in r]
            if wers:
                line += f" avg_wer={sum(wers) / len(wers):.4f}"
            print(line)
    return 0 if all(not r["error"] for r in rows) else 2


if __name__ == "__main__":
    raise SystemExit(main())
