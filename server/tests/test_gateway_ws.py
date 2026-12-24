from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import numpy as np
import pytest
from aiohttp import WSMsgType
from aiohttp.client_exceptions import WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer

from server.app import Gateway
from server.core.types import Intent
from server.pipeline.frames import (
    FRAME_MIC,
    FRAME_MIC_REF,
    FRAME_VOICE,
    build_ws_binary,
)
from server.tests.conftest import make_config


class FakePlayer:
    def __init__(self):
        self.calls = []

    async def play(self, query=""):
        self.calls.append(("play", query))
        return {"ok": True, "track": f"Трек {query}"}

    async def pause(self):
        self.calls.append(("pause",))
        return {"ok": True}

    async def resume(self):
        self.calls.append(("resume",))
        return {"ok": True}

    async def next_track(self):
        self.calls.append(("next",))
        return {"ok": True}

    async def stop(self):
        self.calls.append(("stop",))
        return {"ok": True}


class FakeLlm:
    def __init__(self, answer="Ответ внешней модели."):
        self.answer = answer
        self.calls = []

    async def chat(self, messages):
        self.calls.append(messages)
        await asyncio.sleep(0.01)
        return SimpleNamespace(text=self.answer)

class FakeStreamingLlm:
    def __init__(self, chunks=("Первый факт. ", "Второй факт.")):
        self.chunks = list(chunks)
        self.calls = []

    async def chat(self, messages):  # fallback, не должен использоваться при стриминге
        raise AssertionError("chat не должен вызываться для потокового провайдера")

    async def stream_chat(self, messages):
        self.calls.append(messages)
        for chunk in self.chunks:
            await asyncio.sleep(0.01)
            yield chunk


async def make_client(tmp_path, *, env=None, llm=None, player=None):
    cfg = make_config(tmp_path, **(env or {}))
    gw = Gateway(cfg, music_player=player if player is not None else FakePlayer(), llm=llm)
    client = TestClient(TestServer(gw.build_app()))
    await client.start_server()
    return gw, client


async def ws_connect(client: TestClient, token: str = "test-token"):
    return await client.ws_connect(f"/ws?token={token}")


async def recv_json(ws, timeout=2.0):
    msg = await asyncio.wait_for(ws.receive(), timeout=timeout)
    assert msg.type == WSMsgType.TEXT, f"ожидался текст, получено {msg.type}"
    return json.loads(msg.data)


async def recv_until(ws, pred, timeout=3.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    msgs = []
    while True:
        left = end - loop.time()
        if left <= 0:
            raise AssertionError(f"не дождались сообщения; получено: {msgs}")
        msg = await asyncio.wait_for(ws.receive(), timeout=left)
        if msg.type == WSMsgType.TEXT:
            data = json.loads(msg.data)
        elif msg.type == WSMsgType.BINARY:
            data = msg.data
        else:
            data = msg.data
        msgs.append((msg.type, data))
        if pred(msg, data):
            return msgs


async def test_http_endpoints_and_auth_and_lease(tmp_path):
    gw, client = await make_client(tmp_path)
    try:
        r = await client.get("/health")
        assert r.status == 200
        body = await r.json()
        assert body["status"] == "ok" and body["ready"] is True
        r = await client.get("/ready")
        assert r.status == 200 and (await r.json())["ready"] is True
        r = await client.get("/metrics")
        assert r.status == 200
        text = await r.text()
        assert "voice_gateway_ws_connections_total" in text
        r = await client.get("/last")
        assert r.status == 404 and (await r.json())["enabled"] is False

        with pytest.raises(WSServerHandshakeError) as e:
            await client.ws_connect("/ws")
        assert e.value.status == 401
        with pytest.raises(WSServerHandshakeError) as e:
            await client.ws_connect("/ws?token=wrong")
        assert e.value.status == 401

        ws = await ws_connect(client)
        ack = await recv_json(ws)
        assert ack["type"] == "hello_ack" and ack["protocol"] == 1 and ack["frame_ms"] == 50
        await ws.send_json({"type": "hello", "protocol": 1, "device": "xiaomi-test", "rate": 16000, "channels": 3, "frame_ms": 50})
        ack2 = await recv_json(ws)
        assert ack2["type"] == "hello_ack" and ack2["session_id"] == ack["session_id"]

        with pytest.raises(WSServerHandshakeError) as e:
            await ws_connect(client)
        assert e.value.status == 409
        assert gw.metrics.counters["ws_lease_rejections_total"] == 1

        await ws.send_json({"type": "heartbeat", "seq": 1})
        hb = await recv_json(ws)
        assert hb["type"] == "heartbeat" and "server_ts_ms" in hb

        await ws.close()
        await asyncio.sleep(0.05)
        ws2 = await ws_connect(client)
        ack3 = await recv_json(ws2)
        assert ack3["session_id"] == ack["session_id"]
        assert gw.metrics.counters["ws_reconnects_total"] == 1
        await ws2.close()
        assert gw.metrics.counters["ws_auth_failures_total"] == 2
    finally:
        await client.close()


async def test_audio_frames_audio_chunks_and_errors(tmp_path):
    gw, client = await make_client(tmp_path)
    try:
        ws = await ws_connect(client)
        await recv_json(ws)  # hello_ack
        # v1 50 мс mono
        pcm50 = np.full(800, 1000, dtype="<i2").tobytes()
        await ws.send_bytes(build_ws_binary(FRAME_MIC, pcm50, seq=1, ts_ms=0))
        await asyncio.sleep(0.05)
        assert gw.metrics.counters["audio_ticks_sent_total"] == 1
        assert len(gw.host.audio_chunks) == 1
        assert gw.host.audio_chunks[0].shape == (800,)
        assert gw.host.audio_started is True
        # legacy 50 мс
        await ws.send_bytes(build_ws_binary(FRAME_MIC, pcm50, legacy=True))
        await asyncio.sleep(0.05)
        assert gw.metrics.counters["audio_ticks_sent_total"] == 2
        # compat 40 мс: два кадра → один тик
        pcm40 = np.full(640, 500, dtype="<i2").tobytes()
        await ws.send_bytes(bytes([FRAME_MIC]) + pcm40)
        await ws.send_bytes(bytes([FRAME_MIC]) + pcm40)
        await asyncio.sleep(0.05)
        assert gw.metrics.counters["audio_ticks_sent_total"] == 3
        # MIC_REF 3ch 50 мс = 4800 байт
        ch3 = np.full((800, 3), 200, dtype="<i2").tobytes()
        assert len(ch3) == 4800
        await ws.send_bytes(build_ws_binary(FRAME_MIC_REF, ch3, seq=4, ts_ms=100))
        await asyncio.sleep(0.05)
        assert gw.metrics.counters["audio_ticks_sent_total"] == 4
        # voice_played
        await ws.send_json({"type": "voice_played", "epoch": 1})
        await asyncio.sleep(0.05)
        assert gw.host.voice_played_count == 1
        assert gw.metrics.counters["voice_played_total"] == 1
        duck = await recv_json(ws)
        assert duck["type"] == "duck" and duck["target"] == 1.0
        # битый кадр → error + close 1002
        await ws.send_bytes(bytes([FRAME_MIC]) + b"\x00" * 100)
        err = await recv_json(ws)
        assert err["type"] == "error" and err["code"] == "bad_frame_size"
        close_msg = await asyncio.wait_for(ws.receive(), timeout=2)
        assert close_msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSED)
        assert close_msg.data == 1002
        metrics = await (await client.get("/metrics")).text()
        assert "voice_gateway_ws_frames_invalid_total 1" in metrics
        assert "voice_gateway_rebuffer_ticks" in metrics
    finally:
        await client.close()


async def test_music_command_and_tts_audio(tmp_path):
    player = FakePlayer()
    gw, client = await make_client(tmp_path, player=player)
    try:
        ws = await ws_connect(client)
        await recv_json(ws)
        await ws.send_json({"type": "text", "text": "пауза"})
        msgs = await recv_until(ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "led" and d.get("state") == "idle")
        replies = [d for t, d in msgs if t == WSMsgType.TEXT and d.get("type") == "assistant_reply"]
        assert replies and replies[0]["text"] == "Поставила на паузу"
        assert replies[0]["source"] == "music"
        assert ("pause",) in player.calls
        bins = [d for t, d in msgs if t == WSMsgType.BINARY]
        assert bins, "не пришли голосовые чанки TTS"
        assert all(b[0] == FRAME_VOICE for b in bins)
        assert sum(len(b) - 1 for b in bins) == 4800  # 0.1 c @ 24k mono s16le
        assert gw.metrics.counters["tts_requests_total"] == 1
        assert gw.metrics.counters["music_commands_total"] == 1
        # ducking музыки на время TTS
        ducks = [d for t, d in msgs if t == WSMsgType.TEXT and d.get("type") == "duck"]
        assert ducks and ducks[0]["target"] == 0.04
    finally:
        await client.close()


async def test_tts_failure_text_fallback(tmp_path):
    gw, client = await make_client(tmp_path, env={"LAST_TEXT_ENABLED": "true"})
    try:
        gw.host.fail_tts = True
        ws = await ws_connect(client)
        await recv_json(ws)
        await ws.send_json({"type": "text", "text": "пауза"})
        msgs = await recv_until(ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "led" and d.get("state") == "idle")
        replies = [d for t, d in msgs if t == WSMsgType.TEXT and d.get("type") == "assistant_reply"]
        assert any(r["source"] == "tts_fallback" and r["text"] == "Поставила на паузу" for r in replies)
        assert gw.metrics.counters["text_fallbacks_total"] == 1
        assert gw.metrics.counters["tts_errors_total"] == 1
        last = await (await client.get("/last")).json()
        assert last["enabled"] and last["item"]["source"] == "tts_fallback"
        assert last["item"]["text"] == "Поставила на паузу"
    finally:
        await client.close()


async def test_ha_route_and_miss_cascade(tmp_path):
    llm = FakeLlm("Ответ про свет.")
    gw, client = await make_client(tmp_path, env={"LLM_ENABLED": "true", "OPENAI_API_KEY": "k"}, llm=llm)
    try:
        ws = await ws_connect(client)
        await recv_json(ws)
        await ws.send_json({"type": "text", "text": "включи свет в спальне"})
        msgs = await recv_until(ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "assistant_reply")
        reply = [d for t, d in msgs if t == WSMsgType.TEXT and d.get("type") == "assistant_reply"][0]
        assert reply["text"] == "Готово: включи свет в спальне" and reply["source"] == "ha"
        await recv_until(ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "led" and d.get("state") == "idle")
        assert any(r["type"] == "text" and "свет" in r["text"] for r in gw.host.requests)
        assert not llm.calls

        # HA miss → каскад → general (внешний LLM)
        gw.host.unknown_function = True
        await ws.send_json({"type": "text", "text": "выключи свет на кухне"})
        msgs2 = await recv_until(ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "assistant_reply")
        reply2 = [d for t, d in msgs2 if t == WSMsgType.TEXT and d.get("type") == "assistant_reply"][0]
        assert reply2["text"] == "Ответ про свет." and reply2["source"] == "llm"
        assert llm.calls
        assert gw.metrics.counters["ha_requests_total"] == 2
        await recv_until(ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "led" and d.get("state") == "idle")
        row = gw.journal._conn.execute("SELECT kind, external, source FROM requests ORDER BY id DESC LIMIT 1").fetchone()
        assert row[1] == 1 and row[2] == "llm"
    finally:
        await client.close()


async def test_ha_miss_without_llm_and_general_paths(tmp_path):
    gw, client = await make_client(tmp_path, env={"LLM_ENABLED": "false"})
    try:
        ws = await ws_connect(client)
        await recv_json(ws)
        gw.host.unknown_function = True
        await ws.send_json({"type": "text", "text": "выключи свет на кухне"})
        msgs = await recv_until(ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "assistant_reply")
        reply = [d for t, d in msgs if t == WSMsgType.TEXT and d.get("type") == "assistant_reply"][0]
        assert reply["source"] == "ha_fallback"
        await recv_until(ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "led" and d.get("state") == "idle")

        # общий вопрос без LLM → отказ
        await ws.send_json({"type": "text", "text": "почему небо синее"})
        msgs = await recv_until(ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "assistant_reply")
        reply = [d for t, d in msgs if t == WSMsgType.TEXT and d.get("type") == "assistant_reply"][0]
        assert reply["source"] == "llm_disabled" and "не настроен" in reply["text"]
        await recv_until(ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "led" and d.get("state") == "idle")

        # неизвестная фраза без LLM → уточнение
        await ws.send_json({"type": "text", "text": "абракадабра"})
        msgs = await recv_until(ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "assistant_reply")
        reply = [d for t, d in msgs if t == WSMsgType.TEXT and d.get("type") == "assistant_reply"][0]
        assert reply["source"] == "clarify" and "Уточните" in reply["text"]
        await recv_until(ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "led" and d.get("state") == "idle")
    finally:
        await client.close()


async def test_general_query_with_llm_and_audio_asr_flow(tmp_path):
    llm = FakeLlm("Синий цвет из-за рассеяния.")
    gw, client = await make_client(tmp_path, env={"LLM_ENABLED": "true", "OPENAI_API_KEY": "k"}, llm=llm)
    try:
        ws = await ws_connect(client)
        await recv_json(ws)
        await ws.send_json({"type": "text", "text": "почему небо синее"})
        msgs = await recv_until(ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "assistant_reply")
        reply = [d for t, d in msgs if t == WSMsgType.TEXT and d.get("type") == "assistant_reply"][0]
        assert reply["source"] == "llm" and reply["text"] == "Синий цвет из-за рассеяния."
        await recv_until(ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "led" and d.get("state") == "idle")
        row = gw.journal._conn.execute("SELECT kind, external FROM requests ORDER BY id DESC LIMIT 1").fetchone()
        assert row == ("general_query", 1)

        # аудио → mock ASR инжектирует query_text → TTS
        await gw.host.inject_query_text("пауза")
        pcm = np.full(800, 100, dtype="<i2").tobytes()
        await ws.send_bytes(build_ws_binary(FRAME_MIC, pcm, seq=1, ts_ms=0))
        msgs = await recv_until(ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "assistant_reply")
        reply = [d for t, d in msgs if t == WSMsgType.TEXT and d.get("type") == "assistant_reply"][0]
        assert reply["text"] == "Поставила на паузу" and reply["source"] == "music"
        await recv_until(ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "led" and d.get("state") == "idle")
        assert gw.metrics.counters["queries_total"] == 2
    finally:
        await client.close()


async def test_music_token_missing_returns_clear_error(tmp_path):
    cfg = make_config(tmp_path, YANDEX_MUSIC_TOKEN="")
    gw = Gateway(cfg, llm=None)
    assert gw.music is not None
    client = TestClient(TestServer(gw.build_app()))
    await client.start_server()
    try:
        ws = await ws_connect(client)
        await recv_json(ws)
        await ws.send_json({"type": "text", "text": "пауза"})
        msgs = await recv_until(ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "assistant_reply")
        reply = [d for t, d in msgs if t == WSMsgType.TEXT and d.get("type") == "assistant_reply"][0]
        assert "не задан токен" in reply["text"]
        assert gw.music.state.value == "disabled"
        await recv_until(ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "led" and d.get("state") == "idle")
    finally:
        await client.close()


async def test_general_query_streams_llm_to_tts_segments(tmp_path):
    llm = FakeStreamingLlm()
    gw, client = await make_client(
        tmp_path,
        env={"LLM_ENABLED": "true", "OPENAI_API_KEY": "k"},
        llm=llm,
    )
    try:
        ws = await ws_connect(client)
        await recv_json(ws)
        await ws.send_json({"type": "text", "text": "расскажи интересный факт"})
        msgs = await recv_until(
            ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "assistant_reply"
        )
        reply = [d for t, d in msgs if t == WSMsgType.TEXT and d.get("type") == "assistant_reply"][0]
        assert reply["text"] == "Первый факт. Второй факт."
        assert reply["source"] == "llm"
        idle = [d for t, d in msgs if t == WSMsgType.TEXT and d.get("type") == "led" and d.get("state") == "idle"]
        if not idle:
            await recv_until(
                ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "led" and d.get("state") == "idle"
            )
        tts = [r for r in gw.host.requests if r["type"] == "tts"]
        assert [r["text"] for r in tts] == ["Первый факт.", "Второй факт."]
        assert gw.metrics.counters["llm_stream_requests_total"] == 1
        assert gw.metrics.counters["tts_requests_total"] == 2
        assert any(t == WSMsgType.BINARY for t, _ in msgs)
        await ws.close()
    finally:
        await client.close()


async def test_session_events_forwarded_and_text_without_wake_word(tmp_path):
    gw, client = await make_client(tmp_path)
    try:
        ws = await ws_connect(client)
        await recv_json(ws)
        # события сессии STARTED/REPLY пробрасываются в WS
        await gw.host.on_session_event("STARTED", "s1")
        await gw.host.on_session_event("REPLY", "s1")
        ev1 = await recv_json(ws)
        ev2 = await recv_json(ws)
        assert ev1 == {"type": "session_event", "event": "STARTED", "session_id": "s1"}
        assert ev2 == {"type": "session_event", "event": "REPLY", "session_id": "s1"}
        # текстовая команда без wake word работает сразу
        await ws.send_json({"type": "text", "text": "пауза"})
        msgs = await recv_until(
            ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "assistant_reply"
        )
        reply = [d for t, d in msgs if t == WSMsgType.TEXT and d.get("type") == "assistant_reply"][0]
        assert reply["source"] == "music" and reply["text"] == "Поставила на паузу"
        await ws.close()
    finally:
        await client.close()


async def test_music_and_general_do_not_call_ha_host(tmp_path):
    llm = FakeLlm("Общий ответ.")
    gw, client = await make_client(
        tmp_path, env={"LLM_ENABLED": "true", "OPENAI_API_KEY": "k"}, llm=llm
    )
    try:
        ws = await ws_connect(client)
        await recv_json(ws)
        for phrase in ("пауза", "почему небо синее"):
            await ws.send_json({"type": "text", "text": phrase})
            await recv_until(
                ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "assistant_reply"
            )
        assert [r for r in gw.host.requests if r["type"] == "text"] == []
        assert gw.metrics.counters["ha_requests_total"] == 0
        await ws.close()
    finally:
        await client.close()
