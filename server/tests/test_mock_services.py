from __future__ import annotations

import importlib.util
import json
import threading
import urllib.request
from pathlib import Path

import pytest

from server.providers.llm import LlmError, OpenAiCompatibleProvider

ROOT = Path(__file__).resolve().parents[2]


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(f"script_{name}", ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _start(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return f"http://127.0.0.1:{server.server_address[1]}"


def test_mock_ha_rest_and_mcp_tools():
    mod = _load_script("mock_ha")
    server = mod.create_server("127.0.0.1", 0, token="secret")
    base = _start(server)
    try:
        req = urllib.request.Request(f"{base}/api/", headers={"Authorization": "Bearer secret"})
        with urllib.request.urlopen(req, timeout=3) as resp:
            body = json.loads(resp.read())
        assert body["version"] == "2026.9.0"

        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(f"{base}/api/", timeout=3)
        assert exc.value.code == 401

        def rpc(method, params=None, rid=1):
            data = json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}).encode()
            req = urllib.request.Request(
                f"{base}/api/mcp/assist", data=data,
                headers={"Authorization": "Bearer secret", "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                return json.loads(resp.read())

        tools = rpc("tools/list")["result"]["tools"]
        names = {t["name"] for t in tools}
        assert {"HassTurnOn", "HassTurnOff", "GetLiveContext"} <= names
        call = rpc("tools/call", {"name": "HassTurnOn", "arguments": {"name": "свет в спальне"}})
        assert "Включил light.bedroom" in call["result"]["content"][0]["text"]
        states = json.loads(urllib.request.urlopen(
            urllib.request.Request(f"{base}/api/states", headers={"Authorization": "Bearer secret"}), timeout=3
        ).read())
        by_id = {s["entity_id"]: s["state"] for s in states}
        assert by_id["light.bedroom"] == "on"
    finally:
        server.shutdown()
        server.server_close()


async def test_mock_llm_chat_stream_fail_and_malformed():
    mod = _load_script("mock_llm")
    server = mod.create_server("127.0.0.1", 0)
    base = _start(server)
    try:
        p = OpenAiCompatibleProvider(base_url=f"{base}/v1", api_key="k", model="m",
                                     timeout_s=3, max_retries=0, allow_insecure_http=True)
        resp = await p.chat([{"role": "user", "content": "привет"}])
        assert resp.text == "Ответ: привет"
        chunks = [c async for c in p.stream_chat([{"role": "user", "content": "мир"}])]
        assert "".join(chunks) == "Ответ: мир"
        with pytest.raises(LlmError):
            await p.chat([{"role": "user", "content": "fail"}])
        p2 = OpenAiCompatibleProvider(base_url=f"{base}/v1", api_key="k", model="m",
                                      timeout_s=3, max_retries=0, circuit_failures=100, allow_insecure_http=True)
        with pytest.raises(LlmError):
            await p2.chat([{"role": "user", "content": "malformed:bad_json"}])
    finally:
        server.shutdown()
        server.server_close()


def test_ci_has_host_build_cache_and_mock_scripts_present():
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "actions/cache@v4" in ci
    assert "giga-edge-host" in ci and "pytest" in ci
    assert (ROOT / "scripts" / "mock_ha.py").is_file()
    assert (ROOT / "scripts" / "mock_llm.py").is_file()
