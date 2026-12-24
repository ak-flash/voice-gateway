from __future__ import annotations

import asyncio

import aiohttp
from aiohttp import web

from server.core.monitor import AlertMonitor
from server.tests.test_gateway_ws import FakePlayer, make_client


async def test_monitor_alerts_and_recovery_with_webhook():
    received = []

    async def hook(request):
        received.append(await request.json())
        return web.json_response({"ok": True})

    app = web.Application()
    app.router.add_post("/hook", hook)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        state = {"host": ("ok", "connected")}
        mon = AlertMonitor(lambda: dict(state), interval_s=0, webhook_url=f"http://127.0.0.1:{port}/hook")
        await mon.check_once()
        assert mon.events == []
        state["host"] = ("down", "connection refused")
        await mon.check_once()
        assert mon.events[-1]["event"] == "alert" and mon.events[-1]["component"] == "host"
        await mon.check_once()
        assert len(mon.events) == 1  # без повторов, пока состояние не изменилось
        state["host"] = ("ok", "connected")
        await mon.check_once()
        assert mon.events[-1]["event"] == "recovered"
        assert [r["event"] for r in received] == ["alert", "recovered"]
        snap = mon.snapshot()
        assert snap["components"]["host"]["state"] == "ok"
        assert len(snap["last_events"]) == 2
    finally:
        await runner.cleanup()


async def test_monitor_periodic_start_stop():
    calls = 0

    async def check():
        nonlocal calls
        calls += 1
        return {"host": ("ok", "ok")}

    mon = AlertMonitor(check, interval_s=0.02)
    await mon.start()
    await asyncio.sleep(0.07)
    await mon.stop()
    assert calls >= 2
    assert mon._task is None


async def test_gateway_health_exposes_alert_states(tmp_path):
    gw, client = await make_client(tmp_path)
    try:
        r = await client.get("/health")
        body = await r.json()
        assert "alerts" in body and "components" in body["alerts"]
        comps = body["alerts"]["components"]
        assert set(comps) == {"host", "ha", "music", "llm"}
        assert comps["host"]["state"] == "ok"
        assert comps["llm"]["state"] == "disabled"
        await gw.monitor.check_once()
        assert gw.monitor.states["host"] == "ok"

        # HA недоступен → degraded, host down → alert
        gw.host._connected = False
        gw._ha_last_ok = False
        await gw.monitor.check_once()
        states = gw.monitor.states
        assert states["host"] == "down"
        assert states["ha"] == "degraded"
        assert any(e["event"] == "alert" and e["component"] == "host" for e in gw.monitor.events)
        assert any(e["event"] == "alert" and e["component"] == "ha" for e in gw.monitor.events)
    finally:
        await client.close()
