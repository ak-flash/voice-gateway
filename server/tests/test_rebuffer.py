import numpy as np
import pytest

from server.pipeline.frames import (
    FRAME_MIC,
    FRAME_MIC_REF,
    WS_HEADER_LEN,
    FrameError,
    build_ws_binary,
    parse_ws_binary,
    validate_mic_payload,
)
from server.pipeline.rebuffer import FRAME_BYTES_40MS, FRAME_BYTES_50MS, Rebuffer


def pcm(n: int, value: int = 1000) -> bytes:
    return np.full(n, value, dtype="<i2").tobytes()


def test_exact_50ms_frames_give_one_tick_each():
    rb = Rebuffer()
    ticks = rb.push(pcm(800))
    assert len(ticks) == 1
    assert ticks[0].shape == (800,)
    assert ticks[0].dtype == np.float32
    assert ticks[0][0] == pytest.approx(1000 / 32768.0)
    ticks2 = rb.push(np.full(800, -32768, dtype="<i2").tobytes())
    assert len(ticks2) == 1
    assert ticks2[0][0] == pytest.approx(-1.0)
    assert rb.stats.ticks == 2
    assert rb.buffered_samples() == 0


def test_compat_40ms_frames_accumulate_to_800():
    rb = Rebuffer()
    assert rb.push(pcm(640)) == []
    assert rb.buffered_samples() == 640
    ticks = rb.push(pcm(640))
    assert len(ticks) == 1
    assert len(rb._buf) == 480
    ticks2 = rb.push(pcm(640))
    assert len(ticks2) == 1
    assert rb.buffered_samples() == 320


def test_odd_bytes_trimmed():
    rb = Rebuffer()
    ticks = rb.push(pcm(800) + b"\x00")
    assert len(ticks) == 1
    assert rb.stats.input_samples == 800


def test_overflow_drops_oldest_and_counts():
    rb = Rebuffer(max_buffer_ms=100)  # max 1600 samples
    rb.push(pcm(2400, value=1))
    # buffer capped to 1600, overrun counted; ticks emitted after cap? push caps before emit:
    assert rb.stats.overruns >= 1
    assert rb.stats.dropped_samples >= 800
    assert rb.buffered_samples() <= 1600


def test_pull_tick_underrun_inserts_zeros():
    rb = Rebuffer()
    rb.push(pcm(400, value=1234))
    tick = rb.pull_tick()
    assert tick.shape == (800,)
    assert tick[0] == pytest.approx(1234 / 32768.0)
    assert tick[400] == 0.0
    assert rb.stats.underruns == 1
    assert rb.stats.inserted_samples == 400


def test_timestamp_gap_inserts_samples():
    rb = Rebuffer()
    rb.push(pcm(800), ts_ms=0)
    # следующий кадр через 100 мс должен нести 1600 сэмплов; пришло 800 → вставка 800 нулей
    ticks = rb.push(pcm(800, value=500), ts_ms=100)
    assert len(ticks) == 2
    assert rb.stats.seq_gaps == 1
    assert rb.stats.inserted_samples == 800
    assert ticks[1][0] == 0.0


def test_seq_gap_counted():
    rb = Rebuffer()
    rb.push(pcm(800), seq=1)
    rb.push(pcm(800), seq=5)
    assert rb.stats.seq_gaps == 1


def test_reset():
    rb = Rebuffer()
    rb.push(pcm(400))
    rb.reset()
    assert rb.buffered_samples() == 0
    assert rb._last_ts_ms is None


def test_ws_v1_frame_roundtrip_and_legacy():
    payload = pcm(800)
    v1 = build_ws_binary(FRAME_MIC_REF, payload, seq=42, ts_ms=123456)
    f = parse_ws_binary(v1)
    assert f.tag == FRAME_MIC_REF and f.seq == 42 and f.ts_ms == 123456
    assert f.version == 1 and not f.legacy and f.payload == payload
    legacy = build_ws_binary(FRAME_MIC, payload, legacy=True)
    lf = parse_ws_binary(legacy)
    assert lf.legacy and lf.tag == FRAME_MIC and lf.payload == payload


def test_ws_frame_errors():
    with pytest.raises(FrameError) as e:
        parse_ws_binary(b"")
    assert e.value.code == "empty_frame"
    with pytest.raises(FrameError) as e:
        parse_ws_binary(bytes([0x56, 2, FRAME_MIC]) + b"\x00" * 8)
    assert e.value.code == "unsupported_version"
    with pytest.raises(FrameError) as e:
        parse_ws_binary(bytes([0x99]) + b"\x00" * 10)
    assert e.value.code == "unknown_tag"
    with pytest.raises(FrameError) as e:
        parse_ws_binary(b"\x56\x01" + b"\x00" * 3)
    assert e.value.code == "bad_header"
    with pytest.raises(FrameError) as e:
        parse_ws_binary(b"\x01" + b"\x00" * 70000)
    assert e.value.code == "frame_too_large"


def test_validate_mic_payload_lengths():
    assert validate_mic_payload(FRAME_MIC, bytes(FRAME_BYTES_50MS)) == 50
    assert validate_mic_payload(FRAME_MIC, bytes(FRAME_BYTES_40MS)) == 40
    with pytest.raises(FrameError):
        validate_mic_payload(FRAME_MIC, bytes(FRAME_BYTES_40MS), compat_40ms=False)
    with pytest.raises(FrameError):
        validate_mic_payload(FRAME_MIC, b"\x00" * 100)
    # 3 канала: 50 мс = 4800 байт, 40 мс = 3840
    assert validate_mic_payload(FRAME_MIC_REF, bytes(4800)) == 50
    assert validate_mic_payload(FRAME_MIC_REF, bytes(3840)) == 40


def test_timestamp_jitter_does_not_insert_zeros():
    rb = Rebuffer()
    seq = 1
    ts = 1000
    for i in range(20):
        ticks = rb.push(pcm(800), seq=seq, ts_ms=ts)
        assert len(ticks) == 1
        seq += 1
        ts += 35 if i % 3 == 0 else 57  # джиттер до ±15 мс
    assert rb.stats.inserted_samples == 0
    assert rb.stats.seq_gaps == 0
    assert rb.buffered_samples() == 0


def test_large_timestamp_gap_inserts_zeros():
    rb = Rebuffer()
    assert len(rb.push(pcm(800), seq=1, ts_ms=1000)) == 1
    ticks = rb.push(pcm(800), seq=2, ts_ms=1100)
    assert rb.stats.inserted_samples == 800
    assert rb.stats.seq_gaps == 1
    assert len(ticks) == 2
    assert rb.buffered_samples() == 0
