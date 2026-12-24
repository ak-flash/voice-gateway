import pytest

from server.core.config import ConfigError, load_config
from server.core.security import UrlSecurityError, validate_llm_base_url
from server.providers.llm import LlmError, OpenAiCompatibleProvider


@pytest.mark.parametrize("url", [
    "http://api.openai.com/v1",
    "http://192.168.1.33:8123/v1",
    "https://169.254.169.254/latest",
    "https://127.0.0.1/v1",
    "https://localhost/v1",
    "https://10.0.0.5/v1",
    "https://user:pass@api.openai.com/v1",
    "ftp://api.openai.com/v1",
    "",
])
def test_validate_llm_base_url_rejects_unsafe(url):
    with pytest.raises(UrlSecurityError):
        validate_llm_base_url(url)


def test_validate_llm_base_url_allows_public_https_and_dev_localhost():
    assert validate_llm_base_url("https://api.openai.com/v1/") == "https://api.openai.com/v1"
    assert validate_llm_base_url("http://127.0.0.1:9000/v1", allow_insecure_http=True) == "http://127.0.0.1:9000/v1"
    assert validate_llm_base_url("http://localhost:9000/v1", allow_insecure_http=True) == "http://localhost:9000/v1"


def test_config_rejects_unsafe_llm_base_url():
    with pytest.raises(ConfigError, match="HTTPS|запрещён"):
        load_config(env={"WS_TOKEN": "t", "OPENAI_BASE_URL": "http://192.168.1.33/v1"}, yaml_path=None)
    with pytest.raises(ConfigError, match="HTTPS|запрещён"):
        load_config(env={"WS_TOKEN": "t", "OPENAI_BASE_URL": "https://169.254.169.254/v1"}, yaml_path=None)
    cfg = load_config(env={"WS_TOKEN": "t", "OPENAI_BASE_URL": "https://api.openai.com/v1"}, yaml_path=None)
    assert cfg.llm.base_url == "https://api.openai.com/v1"


async def test_provider_rejects_http_without_dev_flag():
    p = OpenAiCompatibleProvider(base_url="http://127.0.0.1:1/v1", api_key="k", model="m")
    with pytest.raises(LlmError, match="HTTPS"):
        await p.chat([{"role": "user", "content": "hi"}])


async def test_provider_rejects_redirect(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    async def redirect(request):
        raise web.HTTPFound("/other")

    app = web.Application()
    app.router.add_post("/v1/chat/completions", redirect)
    server = TestServer(app)
    await server.start_server()
    try:
        p = OpenAiCompatibleProvider(
            base_url=str(server.make_url("/v1")), api_key="k", model="m",
            timeout_s=3, max_retries=0, allow_insecure_http=True,
        )
        with pytest.raises(LlmError, match="redirect"):
            await p.chat([{"role": "user", "content": "hi"}])
    finally:
        await server.close()
