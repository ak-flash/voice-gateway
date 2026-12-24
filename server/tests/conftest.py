from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.core.config import Config, load_config  # noqa: E402


def make_config(tmp_path: Path, **env: str) -> Config:
    base_env = {
        "WS_TOKEN": "test-token",
        "WS_HOST": "127.0.0.1",
        "WS_PORT": "18765",
        "HEALTH_HOST": "127.0.0.1",
        "HEALTH_PORT": "18080",
        "DATA_DIR": str(tmp_path / "data"),
        "GIGAEDGE_HOST_MODE": "mock",
        "LLM_ENABLED": "false",
        "MUSIC_ENABLED": "true",
        "LAST_TEXT_ENABLED": "false",
        "LOG_LEVEL": "WARNING",
    }
    base_env.update(env)
    cfg = load_config(env=base_env, yaml_path=None)
    return cfg


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return make_config(tmp_path)


@pytest.fixture
def anyio_backend():
    return "asyncio"
