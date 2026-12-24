from __future__ import annotations

import logging
from pathlib import Path

import yaml

from server.core.logging import SecretMaskingFilter, setup_logging
from server.tests.test_gateway_ws import make_client, recv_until, ws_connect
from aiohttp import WSMsgType

ROOT = Path(__file__).resolve().parents[2]


def test_overlay_debug_flags_disabled():
    overlays = sorted((ROOT / "config" / "overlay").glob("**/*.yaml"))
    assert overlays
    for path in overlays:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if "local_debug_enabled" in data:
            assert data["local_debug_enabled"] is False, path
        if "debug_dump_prompt" in data:
            assert data["debug_dump_prompt"] is False, path


def test_env_example_has_no_secrets_and_ignores_models_data():
    env = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "WS_TOKEN=" in env and "OPENAI_API_KEY=" in env
    for line in env.splitlines():
        if line.startswith(("WS_TOKEN=", "OPENAI_API_KEY=", "HA_TOKEN=", "YANDEX_MUSIC_TOKEN=")):
            value = line.split("=", 1)[1].strip()
            assert value in ("", "change-me", "replace-me"), line
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "models/" in gitignore and "data/" in gitignore and ".env" in gitignore
    dockerignore = (ROOT / ".dockerignore")
    if dockerignore.is_file():
        text = dockerignore.read_text(encoding="utf-8")
        assert ".env" in text and "models/" in text and "data/" in text


def test_secret_masking_filter_hides_tokens():
    filt = SecretMaskingFilter(["supersecret-token", "ha-token-123"])
    rec = logging.LogRecord("test", logging.INFO, __file__, 1,
                            "token=%s auth=Bearer abcdef123456", ("supersecret-token",), None)
    filt.filter(rec)
    msg = rec.getMessage()
    assert "supersecret-token" not in msg
    assert "abcdef123456" not in msg
    assert "***" in msg


async def test_phrase_not_in_logs_or_journal(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    gw, client = await make_client(tmp_path)
    try:
        ws = await ws_connect(client)
        await ws.receive()
        phrase = "уникальная секретная фраза 778899"
        await ws.send_json({"type": "text", "text": phrase})
        await recv_until(ws, lambda m, d: m.type == WSMsgType.TEXT and d.get("type") == "assistant_reply")
        assert phrase not in caplog.text
        rows = gw.journal._conn.execute("SELECT kind, source, model FROM requests").fetchall()
        assert rows and all(phrase not in " ".join(str(x) for x in row) for row in rows)
        # в SQLite нет колонок для текста/аудио
        cols = [r[1] for r in gw.journal._conn.execute("PRAGMA table_info(requests)").fetchall()]
        assert not any(c in cols for c in ("text", "transcript", "audio", "prompt"))
        await ws.close()
    finally:
        await client.close()
