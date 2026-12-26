from __future__ import annotations

from server.tests.test_gateway_ws import make_client, ws_connect, recv_json


async def test_debug_payload_and_ui(tmp_path):
    gw, client = await make_client(
        tmp_path,
        env={
            "WS_TOKEN": "super-secret-token",
            "OPENAI_API_KEY": "sk-test-secret-key",
            "LAST_TEXT_ENABLED": "false",
        },
        llm=None,
    )
    gw.config.llm.api_key = "sk-test-secret-key"
    gw.config.llm.enabled = True
    gw.config.music.token = "ym-secret-token"
    gw.config.text.ha_token = "ha-secret-token"
    try:
        r = await client.get("/debug")
        assert r.status == 200
        body = await r.json()
        assert body["status"] == "ok" and body["ready"] is True
        assert body["host"]["mode"] == "mock"
        assert body["host"]["ws_client"] == "disconnected"
        assert body["host"]["ws_leased"] is False
        assert "ws_connections_total" in body["counters"]
        assert body["audio"]["duck_level"] == 0.04
        assert body["last"] == {"enabled": False, "item": None}
        cfg = body["config"]
        assert cfg["music"]["token"] != "ym-secret-token"
        assert cfg["llm"]["api_key"] != "sk-test-secret-key"
        assert cfg["text"]["ha_token"] != "ha-secret-token"
        assert "ha-secret-token" not in await (await client.get("/debug")).text()
        assert "sk-test-secret-key" not in str(body)
        assert "super-secret-token" not in str(body)

        ws = await ws_connect(client, token="super-secret-token")
        await recv_json(ws)
        await ws.send_json({"type": "hello", "protocol": 1, "device": "xiaomi-debug", "rate": 16000,
                            "channels": 3, "frame_ms": 50})
        await recv_json(ws)
        body2 = await (await client.get("/debug")).json()
        assert body2["host"]["ws_client"] == "connected"
        assert body2["host"]["ws_leased"] is True
        assert body2["host"]["device"] == "xiaomi-debug"
        await ws.close()

        ui = await client.get("/debug/ui")
        assert ui.status == 200
        assert ui.content_type == "text/html"
        html = await ui.text()
        assert "/debug" in html and "voice-gateway" in html
        # UI не содержит секретов и кнопок-мутаций
        assert "sk-test-secret-key" not in html
        assert "<form" not in html and "method=\"post\"" not in html
    finally:
        await client.close()
