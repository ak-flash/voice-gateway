import math
import struct

SAMPLE_RATE = 24000


def _tone(freq: float, dur_s: float, amp: float = 0.35) -> bytes:
    n = int(SAMPLE_RATE * dur_s)
    fade = max(1, int(SAMPLE_RATE * 0.015))
    out = bytearray(n * 2)
    peak = int(32767 * amp)
    for i in range(n):
        env = min(1.0, i / fade, (n - 1 - i) / fade)
        val = int(peak * env * math.sin(2.0 * math.pi * freq * i / SAMPLE_RATE))
        struct.pack_into("<h", out, i * 2, val)
    return bytes(out)


def wake_chime_pcm() -> bytes:
    """Clear Google-style ascending 2-tone chime (24kHz mono s16le)."""
    return _tone(783.99, 0.09, 0.38) + _tone(1046.50, 0.13, 0.38)


def sleep_chime_pcm() -> bytes:
    """Soft descending 2-tone chime (24kHz mono s16le)."""
    return _tone(1046.50, 0.08, 0.24) + _tone(783.99, 0.11, 0.24)


def confirm_chime_pcm() -> bytes:
    """Short crisp single-tone ping for instant offline local commands (24kHz mono s16le)."""
    return _tone(1174.66, 0.09, 0.28)


def alarm_chime_pcm() -> bytes:
    """Pleasant 3-pulse ascending bell chime for local timers and alarms (24kHz mono s16le)."""
    gap = b"\x00\x00" * int(SAMPLE_RATE * 0.12)
    pulse = _tone(880.0, 0.11, 0.36) + _tone(1174.66, 0.11, 0.36) + _tone(1567.98, 0.15, 0.38)
    return pulse + gap + pulse + gap + pulse
