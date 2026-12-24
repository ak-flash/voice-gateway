from __future__ import annotations

from aiohttp import WSMsgType

from server.app import detect_dangerous_domain
from server.tests.test_gateway_ws import make_client, recv_json, recv_until, ws_connect


async def _send_and_reply(ws, text):
    await ws.send_json({"type": "text", "text": text})
    msgs = await recv_until(
        ws,
        lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "assistant_reply",
    )
    return [d for t, d in msgs if t == WSMsgType.TEXT and d.get("type") == "assistant_reply"][-1]


def test_detect_dangerous_domains():
    assert detect_dangerous_domain("открой замок входной двери") == "lock"
    assert detect_dangerous_domain("разблокируй дверь") == "lock"
    assert detect_dangerous_domain("включи сигнализацию") == "alarm"
    assert detect_dangerous_domain("сними с охраны") == "alarm"
    assert detect_dangerous_domain("открой ворота гаража") == "garage"
    assert detect_dangerous_domain("включи свет в спальне") is None
    assert detect_dangerous_domain("пауза") is None


async def test_dangerous_domain_requires_confirmation(tmp_path):
    gw, client = await make_client(tmp_path)
    try:
        ws = await ws_connect(client)
        await recv_json(ws)
        reply = await _send_and_reply(ws, "открой замок входной двери")
        assert reply["source"] == "safety"
        assert "опасное действие (lock)" in reply["text"]
        assert [r for r in gw.host.requests if r["type"] == "text"] == []
        assert gw.metrics.counters["dangerous_confirmations_total"] == 1

        reply = await _send_and_reply(ws, "да")
        assert reply["source"] == "ha"
        assert "Готово: открой замок входной двери" == reply["text"]
        texts = [r for r in gw.host.requests if r["type"] == "text"]
        assert [r["text"] for r in texts] == ["открой замок входной двери"]
        assert gw.metrics.counters["dangerous_confirmed_total"] == 1
        await ws.close()
    finally:
        await client.close()


async def test_dangerous_domain_cancel_and_other_command(tmp_path):
    gw, client = await make_client(tmp_path)
    try:
        ws = await ws_connect(client)
        await recv_json(ws)
        reply = await _send_and_reply(ws, "открой ворота")
        assert reply["source"] == "safety" and "(garage)" in reply["text"]
        reply = await _send_and_reply(ws, "нет")
        assert reply["source"] == "safety" and reply["text"] == "Отменено."
        assert gw.metrics.counters["dangerous_cancelled_total"] == 1
        assert [r for r in gw.host.requests if r["type"] == "text"] == []

        reply = await _send_and_reply(ws, "включи сигнализацию")
        assert reply["source"] == "safety" and "(alarm)" in reply["text"]
        # другая команда отменяет ожидание подтверждения и выполняется сама
        reply = await _send_and_reply(ws, "пауза")
        assert reply["source"] == "music"
        assert [r for r in gw.host.requests if r["type"] == "text"] == []
        await ws.close()
    finally:
        await client.close()
