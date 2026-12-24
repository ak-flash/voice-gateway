from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from server.adapters.mock_host import MockGigaEdgeHost
from server.app import Gateway
from server.tests.conftest import make_config
from server.tests.test_gateway_ws import FakePlayer, recv_until, ws_connect


class SilentHost(MockGigaEdgeHost):
    """Host, который принимает запросы, но не отвечает (проверка таймаутов gateway)."""

    async def text_request(self, request_id: str, text: str, **kwargs):
        self.requests.append({"type": "text", "id": request_id, "text": text})

    async def tts_request(self, request_id: str, text: str, voice: str = "voice_1"):
        self.requests.append({"type": "tts", "id": request_id, "text": text})


class CancelHost(SilentHost):
    def __init__(self):
        super().__init__()
        self.cancelled_ids = []

    async def cancel(self, request_id=None):
        self.cancelled_ids.append(request_id)


async def _make(tmp_path, host, env=None):
    cfg = make_config(tmp_path, **(env or {}))
    gw = Gateway(cfg, music_player=FakePlayer(), host=host, llm=None)
    client = TestClient(TestServer(gw.build_app()))
    await client.start_server()
    return gw, client


async def test_ha_timeout_sends_cancel_and_text_fallback(tmp_path):
    host = CancelHost()
    gw, client = await _make(tmp_path, host, {"LLM_TIMEOUT_S": "0.2"})
    try:
        ws = await ws_connect(client)
        await ws.receive()
        await ws.send_json({"type": "text", "text": "включи свет в спальне"})
        msgs = await recv_until(
            ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "assistant_reply"
        )
        reply = [d for t, d in msgs if t == WSMsgType.TEXT and d.get("type") == "assistant_reply"][0]
        assert reply["source"] == "ha_fallback"
        assert "не ответил вовремя" in reply["text"]
        assert host.cancelled_ids and host.cancelled_ids[0].startswith("ha-")
        assert gw.metrics.counters["ha_requests_total"] == 1
        await ws.close()
    finally:
        await client.close()


async def test_tts_timeout_sends_cancel_and_text_fallback(tmp_path):
    host = CancelHost()
    gw, client = await _make(tmp_path, host, {"TTS_TIMEOUT_S": "0.05"})
    try:
        ws = await ws_connect(client)
        await ws.receive()
        await ws.send_json({"type": "text", "text": "пауза"})
        msgs = await recv_until(
            ws,
            lambda m, d: m.type == WSMsgType.TEXT
            and d.get("type") == "assistant_reply"
            and d.get("source") == "tts_fallback",
        )
        fallback = [
            d for t, d in msgs
            if t == WSMsgType.TEXT and d.get("type") == "assistant_reply" and d.get("source") == "tts_fallback"
        ][0]
        assert fallback["text"] == "Поставила на паузу"
        assert host.cancelled_ids and host.cancelled_ids[0].startswith("r-")
        assert gw.metrics.counters["tts_timeouts_total"] == 1
        assert gw.metrics.counters["text_fallbacks_total"] == 1
        await ws.close()
    finally:
        await client.close()


async def test_model_error_callback_updates_health_without_crash(tmp_path):
    host = MockGigaEdgeHost()
    gw, client = await _make(tmp_path, host)
    try:
        await host.on_error({"code": "model_not_loaded", "message": "GigaAM model missing"})
        assert gw.metrics.counters["host_errors_total"] == 1
        assert "model_not_loaded" in gw.health_payload()["host"]["last_error"]
        r = await client.get("/health")
        assert r.status == 200
        body = await r.json()
        assert "model_not_loaded" in body["host"]["last_error"]
    finally:
        await client.close()


class ModelMissingHost(MockGigaEdgeHost):
    async def tts_request(self, request_id: str, text: str, voice: str = "voice_1"):
        self.requests.append({"type": "tts", "id": request_id, "text": text})
        if self.on_error:
            await self.on_error({"code": "tts_model_not_loaded", "message": "VITS model missing", "id": request_id})


async def test_tts_model_not_loaded_falls_back_to_text(tmp_path):
    host = ModelMissingHost()
    gw, client = await _make(tmp_path, host)
    try:
        ws = await ws_connect(client)
        await ws.receive()
        await ws.send_json({"type": "text", "text": "пауза"})
        msgs = await recv_until(
            ws,
            lambda m, d: m.type == WSMsgType.TEXT
            and d.get("type") == "assistant_reply"
            and d.get("source") == "tts_fallback",
        )
        fallback = [
            d for t, d in msgs
            if t == WSMsgType.TEXT and d.get("type") == "assistant_reply" and d.get("source") == "tts_fallback"
        ][0]
        assert fallback["text"] == "Поставила на паузу"
        assert gw.metrics.counters["tts_errors_total"] == 1
        assert "tts_model_not_loaded" in gw.health_payload()["host"]["last_error"]
        await ws.close()
    finally:
        await client.close()


async def test_empty_tts_text_is_skipped(tmp_path):
    host = MockGigaEdgeHost()
    gw, client = await _make(tmp_path, host)
    try:
        await gw._speak_segment("r-empty", "")
        await gw._speak_segment("r-space", "   \n")
        assert [r for r in host.requests if r["type"] == "tts"] == []
        assert gw._tts_pending == set()
    finally:
        await client.close()
