from __future__ import annotations

import json
import sys
import wave

import numpy as np
import pytest
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from server.adapters.vosk_host import VoskHost, float32_to_pcm16
from server.app import Gateway
from server.core.config import ConfigError
from server.pipeline.frames import FRAME_MIC, build_ws_binary
from server.providers.asr_vosk import VoskAsr, VoskUnavailableError, benchmark_wavs, word_error_rate
from server.tests.conftest import make_config


class FakeModel:
    def __init__(self, path):
        self.path = path


class FakeRecognizer:
    script = "пауза"
    emit_on_accept = True

    def __init__(self, model, rate):
        self.model = model
        self.rate = rate
        self.buf = bytearray()
        self.done = False

    def AcceptWaveform(self, data):
        self.buf.extend(data)
        if FakeRecognizer.emit_on_accept and len(self.buf) >= 1600:
            self.buf.clear()
            self.done = True
            return True
        return False

    def Result(self):
        self.done = True
        return json.dumps({"text": FakeRecognizer.script})

    def PartialResult(self):
        return json.dumps({"partial": ""})

    def FinalResult(self):
        if self.done:
            return json.dumps({"text": ""})
        self.done = True
        return json.dumps({"text": FakeRecognizer.script})


class FakeVosk:
    Model = FakeModel
    KaldiRecognizer = FakeRecognizer

    @staticmethod
    def SetLogLevel(level):
        pass


@pytest.fixture
def fake_vosk(monkeypatch, tmp_path):
    FakeRecognizer.script = "пауза"
    FakeRecognizer.emit_on_accept = True
    monkeypatch.setitem(sys.modules, "vosk", FakeVosk)
    model_dir = tmp_path / "vosk-model-small-ru-0.22"
    model_dir.mkdir()
    return model_dir


def test_vosk_missing_model_dir(tmp_path):
    with pytest.raises(FileNotFoundError):
        VoskAsr(tmp_path / "nope")


def test_vosk_unavailable(monkeypatch, tmp_path):
    d = tmp_path / "model"
    d.mkdir()
    monkeypatch.setitem(sys.modules, "vosk", None)
    with pytest.raises(VoskUnavailableError):
        VoskAsr(d)


def test_vosk_transcribe_pcm16_and_wav(fake_vosk, tmp_path):
    asr = VoskAsr(fake_vosk)
    assert asr.transcribe_pcm16(b"\x00\x00" * 1600) == "пауза"
    assert asr.transcribe_pcm16(b"") == ""

    wav = tmp_path / "phrase.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x01\x00" * 1600)
    assert asr.transcribe_wav(wav) == "пауза"
    rows = benchmark_wavs(fake_vosk, [wav])
    assert len(rows) == 1 and rows[0]["text"] == "пауза" and rows[0]["audio_s"] == 0.1
    assert rows[0]["rtf"] >= 0 and rows[0]["error"] == ""
    assert rows[0]["text"] == "пауза"
    # эталон рядом с WAV (.txt) даёт WER
    wav.with_suffix(".txt").write_text("пауза", encoding="utf-8")
    assert benchmark_wavs(fake_vosk, [wav])[0]["wer"] == 0.0


def test_word_error_rate():
    assert word_error_rate("Включи свет", "включи свет") == 0.0
    assert word_error_rate("включи свет", "включи") == 0.5
    assert word_error_rate("включи свет", "выключи свет") == 0.5
    assert word_error_rate("", "") == 0.0
    assert word_error_rate("", "лишнее") == 1.0


def test_vosk_filter_wake_word(fake_vosk):
    asr = VoskAsr(fake_vosk, wake_words=["гига ёж", "окей гугл"])
    assert asr.filter_wake("Гига ёж, включи свет в спальне") == "включи свет в спальне"
    assert asr.filter_wake("Окей гугл пауза") == "пауза"
    assert asr.filter_wake("просто фраза") == ""
    assert asr.filter_wake("гига ёж") == ""
    assert VoskAsr(fake_vosk).filter_wake("любая фраза") == "любая фраза"


def test_float32_to_pcm16_clips_and_handles_nan():
    arr = np.array([0.0, 1.0, -1.0, 2.0, -2.0, np.nan], dtype=np.float32)
    pcm = float32_to_pcm16(arr)
    vals = np.frombuffer(pcm, dtype="<i2")
    assert vals[0] == 0
    assert vals[1] == 32767 and vals[2] == -32767
    assert vals[3] == 32767 and vals[4] == -32767
    assert vals[5] == 0


def test_vosk_config_validation(fake_vosk, tmp_path):
    cfg = make_config(tmp_path, GIGAEDGE_HOST_MODE="vosk", VOSK_MODEL_DIR=str(fake_vosk))
    assert cfg.host.mode == "vosk" and cfg.host.vosk_model_dir == str(fake_vosk)
    with pytest.raises(ConfigError, match="VOSK_MODEL_DIR"):
        make_config(tmp_path, GIGAEDGE_HOST_MODE="vosk", VOSK_MODEL_DIR=str(tmp_path / "missing"))
    cfg2 = make_config(tmp_path, VOSK_WAKE_WORDS="гига ёж, окей гугл")
    assert cfg2.host.vosk_wake_words == ("гига ёж", "окей гугл")


async def test_vosk_host_emits_query_on_finalize(fake_vosk):
    FakeRecognizer.emit_on_accept = False
    FakeRecognizer.script = "гига ёж пауза"
    host = VoskHost(str(fake_vosk), wake_words=["гига ёж"])
    queries, events = [], []
    host.on_query_text = lambda text, sid: _append(queries, (text, sid))
    host.on_session_event = lambda ev, sid: _append(events, (ev, sid))
    await host.start()
    await host.audio_start(rate=16000, tick_ms=50)
    await host.audio_chunk(np.zeros(800, dtype=np.float32), 0)
    assert host.chunks_seen == 1 and host.audio_chunks == []
    await host.audio_stop()
    assert queries == [("пауза", "s1")]
    assert events == [("STARTED", "s1"), ("REPLY", "s1")]
    assert host.audio_started is False


class _FakePlayer:
    def __init__(self):
        self.calls = []

    async def pause(self):
        self.calls.append(("pause",))
        return {"ok": True}

    async def stop(self):
        return {"ok": True}


async def _append(lst, item):
    lst.append(item)


async def _recv_until(ws, pred, timeout=2.0):
    import asyncio

    out = []
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        msg = await asyncio.wait_for(ws.receive(), timeout=max(0.1, end - loop.time()))
        data = None
        if msg.type == WSMsgType.TEXT:
            data = json.loads(msg.data)
        if pred(msg, data):
            out.append((msg, data))
            return out
        out.append((msg, data))
    raise AssertionError("таймаут ожидания сообщения")


async def test_vosk_mode_end_to_end_ws(fake_vosk, tmp_path):
    FakeRecognizer.emit_on_accept = True
    FakeRecognizer.script = "пауза"
    cfg = make_config(tmp_path, GIGAEDGE_HOST_MODE="vosk", VOSK_MODEL_DIR=str(fake_vosk))
    player = _FakePlayer()
    gw = Gateway(cfg, music_player=player, llm=None)
    assert isinstance(gw.host, VoskHost)
    client = TestClient(TestServer(gw.build_app()))
    await client.start_server()
    try:
        ws = await client.ws_connect("/ws?token=test-token")
        await _recv_until(ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "hello_ack")
        await ws.send_json({"type": "hello", "protocol": 1, "device": "vosk-test", "rate": 16000, "frame_ms": 50})
        await _recv_until(ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "hello_ack")
        pcm = np.full(800, 1000, dtype="<i2").tobytes()
        await ws.send_bytes(build_ws_binary(FRAME_MIC, pcm, seq=1, ts_ms=0))
        msgs = await _recv_until(
            ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "assistant_reply"
        )
        reply = [d for _, d in msgs if d and d.get("type") == "assistant_reply"][-1]
        assert reply["text"] == "Поставила на паузу" and reply["source"] == "music"
        assert ("pause",) in player.calls
        await ws.close()
        assert gw.host.chunks_seen == 1
    finally:
        await client.close()
