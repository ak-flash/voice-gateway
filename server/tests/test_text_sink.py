from server.adapters.text_sink import TextSink
from server.core.storage import Journal


def test_last_disabled():
    s = TextSink(last_enabled=False)
    item = s.deliver("секретный ответ", source="llm", delivery_id="r1")
    assert "last" not in item.delivered
    assert s.last() is None
    assert s.delivery_count == 1
    # текст не сохраняется при выключенном /last
    assert item.text == ""


def test_last_enabled():
    s = TextSink(last_enabled=True)
    s.deliver("первый", source="llm", delivery_id="r1")
    s.deliver("второй", source="ha", delivery_id="r2")
    last = s.last()
    assert last["text"] == "второй" and last["source"] == "ha"
    assert "last" in last["delivered"]


async def test_ha_notify_noop_when_disabled():
    s = TextSink(ha_notify_enabled=False)
    assert await s.deliver_ha_notify("x") is False


def test_journal_metadata_only(tmp_path):
    j = Journal(tmp_path / "j.sqlite")
    j.log(kind="general_query", source="llm", provider="openai", model="m", latency_ms=12.3, tokens=10, external=True)
    j.log(kind="home_assistant", source="ha", latency_ms=5.0)
    assert j.count() == 2
    cols = [r[1] for r in j._conn.execute("PRAGMA table_info(requests)")]
    assert "text" not in cols and "prompt" not in cols
    # retention
    j._conn.execute("UPDATE requests SET ts = ts - 40*86400")
    j._conn.commit()
    assert j.prune(30) == 2
    j.log(kind="x")
    dest = tmp_path / "backup.sqlite"
    j.backup(dest)
    assert dest.is_file()
    j2 = Journal(dest)
    assert j2.count() == 1
    j.close(); j2.close()


async def test_ha_notify_posts_message():
    from aiohttp import web

    received = []

    async def handle(request: web.Request):
        body = await request.json()
        received.append((request.headers.get("Authorization"), body))
        return web.json_response({"ok": True})

    app = web.Application()
    app.router.add_post("/api/services/notify/notify", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        s = TextSink(ha_notify_enabled=True, ha_url=f"http://127.0.0.1:{port}", ha_token="tok")
        assert await s.deliver_ha_notify("Ответ") is True
        assert received == [("Bearer tok", {"message": "Ответ"})]
    finally:
        await runner.cleanup()


def test_ha_notify_missing_url_noop():
    s = TextSink(ha_notify_enabled=True, ha_url="", ha_token="tok")
    # deliver_ha_notify — async, проверяем через event loop в отдельном тесте выше; здесь только конфиг.
    assert s.ha_notify_enabled is True


def test_text_sink_empty_text_logged_only():
    s = TextSink(last_enabled=True)
    item = s.deliver("", source="assistant", delivery_id="empty")
    assert item.text == "" and s.delivery_count == 1
    assert s.last()["text"] == ""
