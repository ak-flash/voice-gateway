import asyncio
import json

import aiohttp
import pytest
from aiohttp import web

from server.providers.llm import CircuitOpen, LlmError, LlmNotConfigured, OpenAiCompatibleProvider


async def _start_llm_server():
    async def handle(request: web.Request):
        body = await request.json()
        last = body["messages"][-1]["content"]
        if last == "fail":
            return web.Response(status=500, text="err")
        if last == "slow":
            await asyncio.sleep(2)
        if body.get("stream"):
            resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await resp.prepare(request)
            for part in ("Привет", ", мир"):
                chunk = {"choices": [{"delta": {"content": part}}]}
                await resp.write(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode())
            await resp.write(b"data: [DONE]\n\n")
            return resp
        return web.json_response({
            "choices": [{"message": {"content": f"echo: {last}"}}],
            "usage": {"total_tokens": 7},
        })

    app = web.Application()
    app.router.add_post("/v1/chat/completions", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}/v1"


async def test_chat_success():
    runner, url = await _start_llm_server()
    try:
        p = OpenAiCompatibleProvider(base_url=url, api_key="k", allow_insecure_http=True, model="m", timeout_s=5)
        r = await p.chat([{"role": "user", "content": "привет"}])
        assert r.text == "echo: привет"
        assert r.tokens == 7
        assert r.latency_ms >= 0
    finally:
        await runner.cleanup()


async def test_not_configured():
    p = OpenAiCompatibleProvider(base_url="http://x", api_key="", model="m")
    assert not p.configured
    with pytest.raises(LlmNotConfigured):
        await p.chat([{"role": "user", "content": "x"}])


async def test_retry_on_500_then_error():
    runner, url = await _start_llm_server()
    try:
        p = OpenAiCompatibleProvider(base_url=url, api_key="k", allow_insecure_http=True, model="m", timeout_s=5, max_retries=1)
        with pytest.raises(LlmError):
            await p.chat([{"role": "user", "content": "fail"}])
    finally:
        await runner.cleanup()


async def test_timeout():
    runner, url = await _start_llm_server()
    try:
        p = OpenAiCompatibleProvider(base_url=url, api_key="k", allow_insecure_http=True, model="m", timeout_s=0.2, max_retries=0)
        with pytest.raises(LlmError, match="таймаут"):
            await p.chat([{"role": "user", "content": "slow"}])
    finally:
        await runner.cleanup()


async def test_stream():
    runner, url = await _start_llm_server()
    try:
        p = OpenAiCompatibleProvider(base_url=url, api_key="k", allow_insecure_http=True, model="m", timeout_s=5)
        parts = []
        async for delta in p.stream_chat([{"role": "user", "content": "x"}]):
            parts.append(delta)
        assert "".join(parts) == "Привет, мир"
    finally:
        await runner.cleanup()


async def test_circuit_breaker_opens():
    runner, url = await _start_llm_server()
    try:
        p = OpenAiCompatibleProvider(
            base_url=url, api_key="k", allow_insecure_http=True, model="m", timeout_s=5, max_retries=0,
            circuit_failures=2, circuit_cooldown_s=60,
        )
        for _ in range(2):
            with pytest.raises(LlmError):
                await p.chat([{"role": "user", "content": "fail"}])
        with pytest.raises(CircuitOpen):
            await p.chat([{"role": "user", "content": "ok"}])
    finally:
        await runner.cleanup()
