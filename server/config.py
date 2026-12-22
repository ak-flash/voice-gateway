import os
from dataclasses import dataclass
from pathlib import Path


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


DEFAULT_WAKE_WORDS = [
    "окей гугл",
    "привет гугл",
    "хей гугл",
    "слушай гугл",
    "эй гугл",
]


@dataclass
class Settings:
    host: str
    port: int
    gemini_api_key: str
    gemini_model: str
    gemini_voice: str
    yandex_music_token: str
    takt_webhook_secret: str
    vosk_model_dir: Path
    wake_words: list[str]
    session_log_dir: Path | None = None
    audio_capture_dir: Path | None = None
    dialog_idle_timeout_sec: float = 15.0
    music_idle_timeout_sec: float = 10.0
    barge_in_rms: int = 1400
    duck_level: float = 0.04
    aec_stream_delay_ms: int = 40
    aec_dual_mic: bool = True
    aec_output_gain: float = 12.0
    aec_music_output_gain: float = 11.0
    local_cmd_window_sec: float = 3.5
    local_cmd_max_window_sec: float = 5.5
    ws_keepalive_sec: float = 12.0
    usd_rub_rate: float = 95.0
    resumption_ttl_sec: float = 1800.0
    timers_file: Path | None = None
    takt_bridge_env: Path | None = None
    takt_lead_poll_sec: float = 2.0


def load_settings() -> Settings:
    load_dotenv(Path(__file__).with_name(".env"))
    raw_ww = os.environ.get("WAKE_WORDS", "").strip()
    wake_words = [w.strip().lower() for w in raw_ww.split(",") if w.strip()] if raw_ww else list(DEFAULT_WAKE_WORDS)
    default_model = Path(__file__).with_name("models") / "vosk-model-small-ru-0.22"
    default_log_dir = Path(__file__).resolve().parent.parent / "content_log" / "sessions"
    if "SESSION_LOG_DIR" in os.environ:
        raw_log_dir = os.environ["SESSION_LOG_DIR"].strip()
        session_log_dir = Path(raw_log_dir) if raw_log_dir else None
    else:
        session_log_dir = default_log_dir

    record_audio = os.environ.get("RECORD_AUDIO", "1").strip() != "0"
    default_audio_dir = Path(__file__).resolve().parent.parent / "media" / "06_captured_audio"
    audio_capture_dir = (
        Path(os.environ.get("AUDIO_CAPTURE_DIR", str(default_audio_dir)))
        if (record_audio and session_log_dir is not None)
        else None
    )
    default_timers_file = Path(__file__).with_name("timers.json")
    if "TIMERS_FILE" in os.environ:
        raw_tf = os.environ["TIMERS_FILE"].strip()
        timers_file = Path(raw_tf) if raw_tf else None
    else:
        timers_file = default_timers_file
    if "TAKT_BRIDGE_ENV" in os.environ:
        raw_be = os.environ["TAKT_BRIDGE_ENV"].strip()
        takt_bridge_env = Path(raw_be) if raw_be else None
    else:
        takt_bridge_env = None
    return Settings(
        host=os.environ.get("SPEAKER_HOST", "0.0.0.0"),
        port=int(os.environ.get("SPEAKER_PORT", "8765")),
        gemini_api_key=os.environ.get("GEMINI_API_KEY", ""),
        gemini_model=os.environ.get("GEMINI_MODEL", "gemini-4-live"),
        gemini_voice=os.environ.get("GEMINI_VOICE", "Leda"),
        yandex_music_token=os.environ.get("YANDEX_MUSIC_TOKEN", "").split("&")[0].strip(),
        takt_webhook_secret=os.environ.get("TAKT_WEBHOOK_SECRET", ""),
        vosk_model_dir=Path(os.environ.get("VOSK_MODEL_DIR", str(default_model))),
        wake_words=wake_words,
        session_log_dir=session_log_dir,
        audio_capture_dir=audio_capture_dir,
        dialog_idle_timeout_sec=float(os.environ.get("DIALOG_IDLE_TIMEOUT", "15.0")),
        music_idle_timeout_sec=float(os.environ.get("MUSIC_IDLE_TIMEOUT", "10.0")),
        barge_in_rms=int(os.environ.get("BARGE_IN_RMS", "1400")),
        duck_level=float(os.environ.get("DUCK_LEVEL", "0.04")),
        aec_stream_delay_ms=int(os.environ.get("AEC_DELAY_MS", "40")),
        aec_dual_mic=os.environ.get("AEC_DUAL_MIC", "1").strip() != "0",
        aec_output_gain=float(os.environ.get("AEC_OUT_GAIN", "12.0")),
        aec_music_output_gain=float(os.environ.get("AEC_MUSIC_OUT_GAIN", "11.0")),
        local_cmd_window_sec=float(os.environ.get("LOCAL_CMD_WINDOW_SEC", "3.5")),
        local_cmd_max_window_sec=float(os.environ.get("LOCAL_CMD_MAX_WINDOW_SEC", "5.5")),
        ws_keepalive_sec=float(os.environ.get("WS_KEEPALIVE_SEC", "12.0")),
        usd_rub_rate=float(os.environ.get("USD_RUB_RATE", "95.0")),
        resumption_ttl_sec=float(os.environ.get("RESUMPTION_TTL_SEC", "1800.0")),
        timers_file=timers_file,
        takt_bridge_env=takt_bridge_env,
        takt_lead_poll_sec=float(os.environ.get("TAKT_LEAD_POLL_SEC", "2.0")),
    )
