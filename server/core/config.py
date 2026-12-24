from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

import yaml

from server.core.security import UrlSecurityError, validate_llm_base_url

ROOT = Path(__file__).resolve().parents[2]


class ConfigError(ValueError):
    """Понятная ошибка конфигурации на старте."""


@dataclass
class WsConfig:
    token: str = ""
    host: str = "0.0.0.0"
    port: int = 8765
    compat_frames_40ms: bool = True
    allow_insecure: bool = False


@dataclass
class HealthConfig:
    host: str = "0.0.0.0"
    port: int = 8080


@dataclass
class AudioConfig:
    input_rate: int = 16000
    tick_ms: int = 50
    tick_samples: int = 800
    aec_enabled: bool = False
    max_buffer_ms: int = 200
    duck_level: float = 0.04


@dataclass
class HostConfig:
    mode: str = "mock"  # mock | ipc | vosk (baseline/test)
    socket: str = "/run/voice-gateway/gigaedge.sock"
    startup_timeout_s: float = 30.0
    vosk_model_dir: str = "./models/vosk-model-small-ru-0.22"
    vosk_wake_words: tuple[str, ...] = field(default_factory=tuple)


@dataclass
class LlmConfig:
    enabled: bool = False
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    api_key: str = ""
    timeout_s: float = 20.0
    proxy: str = ""
    fallback_on_ha_miss: bool = True
    allow_insecure_http: bool = False


@dataclass
class TtsConfig:
    timeout_s: float = 15.0

@dataclass
class MusicConfig:
    enabled: bool = True
    token: str = ""


@dataclass
class TextConfig:
    last_enabled: bool = False
    ha_notify_enabled: bool = False
    ha_url: str = ""
    ha_token: str = ""


@dataclass
class MonitorConfig:
    interval_s: float = 30.0
    webhook_url: str = ""
    webhook_timeout_s: float = 3.0

@dataclass
class StorageConfig:
    data_dir: str = "./data"


@dataclass
class Config:
    ws: WsConfig = field(default_factory=WsConfig)
    health: HealthConfig = field(default_factory=HealthConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    host: HostConfig = field(default_factory=HostConfig)
    llm: LlmConfig = field(default_factory=LlmConfig)
    tts: TtsConfig = field(default_factory=TtsConfig)
    music: MusicConfig = field(default_factory=MusicConfig)
    text: TextConfig = field(default_factory=TextConfig)
    monitor: MonitorConfig = field(default_factory=MonitorConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    log_level: str = "INFO"

    def validate(self) -> None:
        if not self.ws.allow_insecure and not self.ws.token:
            raise ConfigError("WS_TOKEN обязателен (или явно ALLOW_INSECURE=1 для dev)")
        try:
            validate_llm_base_url(self.llm.base_url, allow_insecure_http=self.llm.allow_insecure_http)
        except UrlSecurityError as exc:
            raise ConfigError(str(exc)) from exc
        for name, port in (("WS_PORT", self.ws.port), ("HEALTH_PORT", self.health.port)):
            if not (1 <= int(port) <= 65535):
                raise ConfigError(f"{name} должен быть в диапазоне 1..65535, получено {port}")
        if self.ws.port == self.health.port:
            raise ConfigError("WS_PORT и HEALTH_PORT должны различаться")
        if self.audio.tick_ms != 50 or self.audio.tick_samples != 800:
            raise ConfigError("GigaEdge graph A требует тик ровно 50 мс = 800 сэмплов")
        if self.audio.input_rate != 16000:
            raise ConfigError("Входной rate должен быть 16000 Гц")
        if self.host.mode not in ("mock", "ipc", "vosk"):
            raise ConfigError(f"GIGAEDGE_HOST_MODE должен быть mock, ipc или vosk, получено {self.host.mode}")
        if self.host.mode == "ipc" and not self.host.socket:
            raise ConfigError("GIGAEDGE_HOST_SOCKET обязателен в режиме ipc")
        if self.host.mode == "vosk":
            if not self.host.vosk_model_dir:
                raise ConfigError("VOSK_MODEL_DIR обязателен в режиме vosk")
            if not Path(self.host.vosk_model_dir).is_dir():
                raise ConfigError(f"VOSK_MODEL_DIR не найден: {self.host.vosk_model_dir}")
        if self.llm.timeout_s <= 0:
            raise ConfigError("LLM_TIMEOUT_S должен быть > 0")
        if self.llm.timeout_s <= 0:
            raise ConfigError("LLM_TIMEOUT_S должен быть > 0")
        if self.tts.timeout_s <= 0:
            raise ConfigError("TTS_TIMEOUT_S должен быть > 0")
        if self.monitor.interval_s < 0:
            raise ConfigError("MONITOR_INTERVAL_S должен быть >= 0")
        if self.llm.enabled and not self.llm.api_key:
            raise ConfigError("LLM_ENABLED=true, но OPENAI_API_KEY пуст")



def load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def _bool(v: Any, default: bool = False) -> bool:
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _get(env: Mapping[str, str], key: str, default: Any) -> Any:
    v = env.get(key)
    return default if v is None or v == "" else v


def load_config(
    env: Mapping[str, str] | None = None,
    *,
    env_path: Path | None = None,
    yaml_path: Path | None = None,
) -> Config:
    if env_path is not None:
        load_dotenv(env_path)
    e: Mapping[str, str] = os.environ if env is None else env
    base: dict[str, Any] = {}
    yp = yaml_path if yaml_path is not None else ROOT / "config" / "config.yaml"
    if yp.is_file():
        loaded = yaml.safe_load(yp.read_text(encoding="utf-8")) or {}
        if not isinstance(loaded, dict):
            raise ConfigError(f"{yp}: ожидался YAML-объект")
        base = loaded

    ws_b = base.get("ws") or {}
    health_b = base.get("health") or {}
    audio_b = base.get("audio") or {}
    host_b = base.get("host") or {}
    llm_b = base.get("llm") or {}
    tts_b = base.get("tts") or {}
    music_b = base.get("music") or {}
    text_b = base.get("text") or {}
    monitor_b = base.get("monitor") or {}
    storage_b = base.get("storage") or {}

    try:
        cfg = Config(
            ws=WsConfig(
                token=str(_get(e, "WS_TOKEN", ws_b.get("token", ""))),
                host=str(_get(e, "WS_HOST", ws_b.get("host", "0.0.0.0"))),
                port=int(_get(e, "WS_PORT", ws_b.get("port", 8765))),
                compat_frames_40ms=_bool(_get(e, "WS_COMPAT_40MS", ws_b.get("compat_frames_40ms", True)), True),
                allow_insecure=_bool(_get(e, "ALLOW_INSECURE", ws_b.get("allow_insecure", False))),
            ),
            health=HealthConfig(
                host=str(_get(e, "HEALTH_HOST", health_b.get("host", "0.0.0.0"))),
                port=int(_get(e, "HEALTH_PORT", health_b.get("port", 8080))),
            ),
            audio=AudioConfig(
                input_rate=int(_get(e, "AUDIO_INPUT_RATE", audio_b.get("input_rate", 16000))),
                tick_ms=int(_get(e, "AUDIO_TICK_MS", audio_b.get("tick_ms", 50))),
                tick_samples=int(_get(e, "AUDIO_TICK_SAMPLES", audio_b.get("tick_samples", 800))),
                aec_enabled=_bool(_get(e, "AEC_ENABLED", audio_b.get("aec_enabled", False))),
                max_buffer_ms=int(_get(e, "AUDIO_MAX_BUFFER_MS", audio_b.get("max_buffer_ms", 200))),
            ),
            host=HostConfig(
                mode=str(_get(e, "GIGAEDGE_HOST_MODE", host_b.get("mode", "mock"))).lower(),
                socket=str(_get(e, "GIGAEDGE_HOST_SOCKET", host_b.get("socket", "/run/voice-gateway/gigaedge.sock"))),
                startup_timeout_s=float(_get(e, "GIGAEDGE_STARTUP_TIMEOUT_S", host_b.get("startup_timeout_s", 30.0))),
                vosk_model_dir=str(_get(e, "VOSK_MODEL_DIR", host_b.get("vosk_model_dir", "./models/vosk-model-small-ru-0.22"))),
                vosk_wake_words=tuple(
                    w.strip()
                    for w in str(_get(e, "VOSK_WAKE_WORDS", "")).split(",")
                    if w.strip()
                ) or tuple(host_b.get("vosk_wake_words") or ()),
            ),
            llm=LlmConfig(
                enabled=_bool(_get(e, "LLM_ENABLED", llm_b.get("enabled", False))),
                base_url=str(_get(e, "OPENAI_BASE_URL", llm_b.get("base_url", "https://api.openai.com/v1"))).rstrip("/"),
                model=str(_get(e, "OPENAI_MODEL", llm_b.get("model", "gpt-4o-mini"))),
                api_key=str(_get(e, "OPENAI_API_KEY", llm_b.get("api_key", ""))),
                timeout_s=float(_get(e, "LLM_TIMEOUT_S", llm_b.get("timeout_s", 20.0))),
                proxy=str(_get(e, "HTTP_PROXY", llm_b.get("proxy", ""))),
                fallback_on_ha_miss=_bool(_get(e, "LLM_FALLBACK", "general" if llm_b.get("fallback_on_ha_miss", True) else "none") == "general", True),
                allow_insecure_http=_bool(_get(e, "LLM_ALLOW_INSECURE_HTTP", llm_b.get("allow_insecure_http", False)), False),
            ),
            tts=TtsConfig(
                timeout_s=float(_get(e, "TTS_TIMEOUT_S", tts_b.get("timeout_s", 15.0))),
            ),
            music=MusicConfig(
                enabled=_bool(_get(e, "MUSIC_ENABLED", music_b.get("enabled", True)), True),
                token=str(_get(e, "YANDEX_MUSIC_TOKEN", music_b.get("token", ""))).split("&")[0].strip(),
            ),
            text=TextConfig(
                last_enabled=_bool(_get(e, "LAST_TEXT_ENABLED", text_b.get("last_enabled", False))),
                ha_notify_enabled=_bool(_get(e, "HA_NOTIFY_ENABLED", text_b.get("ha_notify_enabled", False))),
                ha_url=str(_get(e, "HA_URL", text_b.get("ha_url", ""))).rstrip("/"),
                ha_token=str(_get(e, "HA_TOKEN", text_b.get("ha_token", ""))),
            ),
            monitor=MonitorConfig(
                interval_s=float(_get(e, "MONITOR_INTERVAL_S", monitor_b.get("interval_s", 30.0))),
                webhook_url=str(_get(e, "ALERT_WEBHOOK_URL", monitor_b.get("webhook_url", ""))),
                webhook_timeout_s=float(_get(e, "ALERT_WEBHOOK_TIMEOUT_S", monitor_b.get("webhook_timeout_s", 3.0))),
            ),
            storage=StorageConfig(data_dir=str(_get(e, "DATA_DIR", storage_b.get("data_dir", "./data")))),
            log_level=str(_get(e, "LOG_LEVEL", "INFO")).upper(),
        )
    except (TypeError, ValueError) as exc:
        if isinstance(exc, ConfigError):
            raise
        raise ConfigError(f"Некорректное значение конфигурации: {exc}") from exc
    cfg.validate()
    return cfg


def mask_secret(value: str, keep: int = 4) -> str:
    if not value:
        return "<empty>"
    if len(value) <= keep * 2:
        return "***"
    return f"{value[:keep]}…{value[-keep:]}"
