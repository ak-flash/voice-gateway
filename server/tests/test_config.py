import pytest

from server.core.config import ConfigError, load_config, mask_secret


def test_missing_token_rejected():
    with pytest.raises(ConfigError, match="WS_TOKEN"):
        load_config(env={"WS_TOKEN": "", "ALLOW_INSECURE": "false"}, yaml_path=None)


def test_allow_insecure_dev():
    cfg = load_config(env={"ALLOW_INSECURE": "1", "WS_TOKEN": ""}, yaml_path=None)
    assert cfg.ws.allow_insecure is True


@pytest.mark.parametrize("env,match", [
    ({"WS_PORT": "0"}, "WS_PORT"),
    ({"WS_PORT": "70000"}, "WS_PORT"),
    ({"WS_PORT": "8765", "HEALTH_PORT": "8765"}, "различаться"),
    ({"AUDIO_TICK_MS": "40"}, "50 мс"),
    ({"AUDIO_INPUT_RATE": "8000"}, "16000"),
    ({"GIGAEDGE_HOST_MODE": "bad"}, "mock, ipc или vosk"),
    ({"LLM_ENABLED": "true", "OPENAI_API_KEY": ""}, "OPENAI_API_KEY"),
    ({"LLM_TIMEOUT_S": "0"}, "LLM_TIMEOUT_S"),
    ({"TTS_TIMEOUT_S": "0"}, "TTS_TIMEOUT_S"),
])
def test_validation_errors(env, match):
    base = {"WS_TOKEN": "t"}
    base.update(env)
    with pytest.raises(ConfigError, match=match):
        load_config(env=base, yaml_path=None)


def test_env_overrides_yaml(tmp_path):
    yp = tmp_path / "c.yaml"
    yp.write_text("ws:\n  token: from-yaml\n  port: 9000\nllm:\n  enabled: false\n", encoding="utf-8")
    cfg = load_config(env={"WS_TOKEN": "from-env", "WS_PORT": "9001"}, yaml_path=yp)
    assert cfg.ws.token == "from-env"
    assert cfg.ws.port == 9001
    assert cfg.health.port == 8080


def test_mask_secret():
    assert mask_secret("") == "<empty>"
    assert mask_secret("abc") == "***"
    s = "abcdef1234567890"
    m = mask_secret(s)
    assert s not in m and "…" in m


def test_secret_masking_filter():
    import logging
    from server.core.logging import SecretMaskingFilter

    f = SecretMaskingFilter(["supersecret-token", "yandex-key-123456"])
    rec = logging.LogRecord(
        "x", logging.INFO, __file__, 1,
        "token=%s auth=Bearer abc.def.ghi yandex=%s", ("supersecret-token", "yandex-key-123456"), None
    )
    assert f.filter(rec) is True
    msg = rec.getMessage()
    assert "supersecret-token" not in msg
    assert "yandex-key-123456" not in msg
    assert "Bearer ***" in msg
