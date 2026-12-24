import numpy as np
import pytest

from server.providers.tts import (
    TtsPipeline,
    float32_to_s16le,
    resample_pcm16,
    s16le_to_float32,
)


def test_float32_to_s16le_clipping_and_roundtrip():
    arr = np.array([0.0, 1.0, -1.0, 2.0, -2.0, 0.5, np.nan], dtype=np.float32)
    pcm = float32_to_s16le(arr)
    vals = np.frombuffer(pcm, dtype="<i2")
    assert vals[0] == 0
    assert vals[1] == 32767 and vals[2] == -32767
    assert vals[3] == 32767 and vals[4] == -32767
    assert vals[5] == pytest.approx(16383, abs=1)
    assert vals[6] == 0
    back = s16le_to_float32(pcm)
    assert back[0] == 0.0 and np.isfinite(back).all()


def test_odd_bytes_trim():
    assert len(float32_to_s16le(np.zeros(3, dtype=np.float32))) == 6
    assert len(s16le_to_float32(b"\x00" * 5)) == 2


def test_resample_ratio():
    pcm16 = (np.sin(np.linspace(0, 6.28, 1600)) * 10000).astype("<i2").tobytes()
    up = resample_pcm16(pcm16, 16000, 24000)
    assert len(up) // 2 == 2400
    down = resample_pcm16(up, 24000, 16000)
    assert len(down) // 2 == 1600
    assert resample_pcm16(b"", 16000, 24000) == b""


async def test_pipeline_chunks_and_is_last():
    sent = []
    cleared = []

    async def on_pcm(pcm):
        sent.append(pcm)

    async def on_clear():
        cleared.append(True)

    p = TtsPipeline(on_voice_pcm=on_pcm, on_clear_voice=on_clear)
    await p.on_start("r1", 24000)
    samples = np.full(24000, 0.5, dtype=np.float32)  # 1 сек
    await p.on_chunk("r1", samples[:12000], False)
    assert sum(len(x) for x in sent) == 24000  # 0.5 c = 5 * 4800 байт
    assert len(sent) == 5
    await p.on_chunk("r1", samples[12000:], True)
    assert sum(len(x) for x in sent) == 48000
    assert len(sent) == 10
    await p.on_end("r1")
    await p.cancel()
    assert cleared == [True]
    assert p.active_ids == set()


async def test_pipeline_resamples_to_target():
    sent = []

    async def on_pcm(pcm):
        sent.append(pcm)

    p = TtsPipeline(source_rate=24000, target_rate=16000, on_voice_pcm=on_pcm)
    await p.on_start("r", 24000)
    await p.on_chunk("r", np.full(2400, 0.1, dtype=np.float32), True)
    assert sum(len(x) for x in sent) == 1600 * 2


async def test_pipeline_remainder_flushed_on_last():
    sent = []

    async def on_pcm(pcm):
        sent.append(pcm)

    p = TtsPipeline(on_voice_pcm=on_pcm)
    await p.on_start("r", 24000)
    await p.on_chunk("r", np.zeros(100, dtype=np.float32), True)
    assert len(sent) == 1 and len(sent[0]) == 200


async def test_empty_text_and_empty_chunk_do_not_emit():
    sent = []

    async def on_pcm(pcm):
        sent.append(pcm)

    p = TtsPipeline(on_voice_pcm=on_pcm)
    await p.on_start("empty", 24000)
    await p.on_chunk("empty", np.zeros(0, dtype=np.float32), False)
    await p.on_chunk("empty", np.zeros(0, dtype=np.float32), True)
    await p.on_end("empty")
    assert sent == []
    assert p.active_ids == set()
    # пустой текст/запрос не ломает TTS pipeline
    assert p.chunks_sent == 0
