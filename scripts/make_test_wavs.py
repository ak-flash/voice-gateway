#!/usr/bin/env python3
"""Generate small anonymized 16 kHz mono WAV files for protocol tests."""
import math, struct, wave
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "tests" / "data"
OUT.mkdir(parents=True, exist_ok=True)


def write(name: str, seconds: float, freq: float | None, amp: float = 0.2):
    n = int(16000 * seconds)
    path = OUT / name
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        data = bytearray()
        for i in range(n):
            v = int(32767 * amp * math.sin(2 * math.pi * freq * i / 16000)) if freq else 0
            data += struct.pack("<h", v)
        w.writeframes(bytes(data))
    print("wrote", path)


for name, sec, freq in [
    ("tone_440_1s.wav", 1.0, 440.0),
    ("tone_880_2s.wav", 2.0, 880.0),
    ("silence_1s.wav", 1.0, None),
    ("noise_1s.wav", 1.0, 0.0),
]:
    write(name, sec, freq if freq else None, 0.05 if name.startswith("noise") else 0.2)
