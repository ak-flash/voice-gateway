from __future__ import annotations

from dataclasses import dataclass

FRAME_MIC = 0x01
FRAME_VOICE = 0x02
FRAME_MUSIC = 0x03
FRAME_MIC_REF = 0x04

WS_MAGIC = 0x56  # 'V'
WS_VERSION = 0x01
WS_HEADER_LEN = 11  # magic+version+tag+seq(4)+ts(4)
MAX_FRAME_BYTES = 64 * 1024
ALLOWED_TAGS = {FRAME_MIC, FRAME_VOICE, FRAME_MUSIC, FRAME_MIC_REF}


class FrameError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class WsFrame:
    tag: int
    payload: bytes
    seq: int = 0
    ts_ms: int = 0
    version: int = 0
    legacy: bool = True


def parse_ws_binary(data: bytes, *, max_frame_bytes: int = MAX_FRAME_BYTES) -> WsFrame:
    if not data:
        raise FrameError("empty_frame", "пустой бинарный кадр")
    if len(data) > max_frame_bytes:
        raise FrameError("frame_too_large", f"кадр {len(data)} байт > {max_frame_bytes}")
    if data[0] == WS_MAGIC:
        if len(data) < WS_HEADER_LEN:
            raise FrameError("bad_header", "короткий v1-заголовок")
        version = data[1]
        if version != WS_VERSION:
            raise FrameError("unsupported_version", f"неподдерживаемая версия кадра {version}")
        tag = data[2]
        seq = int.from_bytes(data[3:7], "big")
        ts_ms = int.from_bytes(data[7:11], "big")
        payload = data[WS_HEADER_LEN:]
        if tag not in ALLOWED_TAGS:
            raise FrameError("unknown_tag", f"неизвестный тег {tag:#x}")
        return WsFrame(tag=tag, payload=payload, seq=seq, ts_ms=ts_ms, version=version, legacy=False)
    tag = data[0]
    if tag not in ALLOWED_TAGS:
        raise FrameError("unknown_tag", f"неизвестный тег {tag:#x}")
    return WsFrame(tag=tag, payload=data[1:], legacy=True)


def build_ws_binary(tag: int, payload: bytes, *, seq: int = 0, ts_ms: int = 0, legacy: bool = False) -> bytes:
    if legacy:
        return bytes([tag]) + payload
    header = bytes([WS_MAGIC, WS_VERSION, tag]) + int(seq).to_bytes(4, "big") + int(ts_ms).to_bytes(4, "big")
    return header + payload


def validate_mic_payload(tag: int, payload: bytes, *, compat_40ms: bool = True) -> int:
    """Проверяет длину входящего MIC/MIC_REF кадра; возвращает длительность в мс."""
    channels = 3 if tag == FRAME_MIC_REF else 1
    bytes_per_ms = 16000 * channels * 2 // 1000  # 32 для mono, 96 для 3ch
    size = len(payload)
    if size == 50 * bytes_per_ms:
        return 50
    if compat_40ms and size == 40 * bytes_per_ms:
        return 40
    raise FrameError(
        "bad_frame_size",
        f"кадр тега {tag:#x}: {size} байт, ожидалось {50 * bytes_per_ms} (50 мс)"
        + (f" или {40 * bytes_per_ms} (40 мс compat)" if compat_40ms else ""),
    )
