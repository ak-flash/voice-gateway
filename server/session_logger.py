import json
import re
import threading
import time
import wave
from datetime import datetime
from pathlib import Path
from typing import Any

WAKE_MD_KEYWORDS = (
    "гугл",
    "гугол",
    "окей",
    "о кей",
)


class SessionLogger:
    """Thread-safe real-time session recorder writing structured JSONL, Markdown, and clean dialog WAVs."""

    def __init__(self, log_dir: Path | None, audio_dir: Path | None = None):
        self._lock = threading.Lock()
        self._t0 = time.monotonic()
        self._dialog_id = 0
        self._in_dialog = False
        self._jsonl_path: Path | None = None
        self._md_path: Path | None = None
        self._session_audio_dir: Path | None = None
        self._jsonl_fp = None
        self._md_fp = None
        self._mic_wav: wave.Wave_write | None = None
        self._model_wav: wave.Wave_write | None = None
        self._ref_wav: wave.Wave_write | None = None
        self._mic_wav_name: str | None = None
        self._model_wav_name: str | None = None
        self._ref_wav_name: str | None = None

        if log_dir is None:
            return

        log_dir = Path(log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        today = datetime.now().strftime("%Y-%m-%d")
        next_num = self._next_session_number(log_dir, today)
        stem = f"{today}_session_{next_num:02d}"
        self._jsonl_path = log_dir / f"{stem}.jsonl"
        self._md_path = log_dir / f"{stem}.md"
        self._jsonl_fp = self._jsonl_path.open("a", encoding="utf-8")
        self._md_fp = self._md_path.open("a", encoding="utf-8")

        if audio_dir is not None:
            self._session_audio_dir = Path(audio_dir) / stem
            self._session_audio_dir.mkdir(parents=True, exist_ok=True)

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        audio_info = f"\n- **Аудио:** `{self._session_audio_dir}`" if self._session_audio_dir else ""
        self._write_md(
            f"# Сессия {today} #{next_num:02d}\n\n"
            f"- **Старт:** {now_str}\n"
            f"- **JSONL:** `{self._jsonl_path.name}`{audio_info}\n\n"
            "## События до диалогов\n"
        )

    @staticmethod
    def _next_session_number(log_dir: Path, today: str) -> int:
        pattern = re.compile(rf"^{re.escape(today)}_session_(\d+)")
        max_num = 0
        for p in log_dir.iterdir():
            m = pattern.match(p.name)
            if m:
                max_num = max(max_num, int(m.group(1)))
        return max_num + 1

    @property
    def jsonl_path(self) -> Path | None:
        return self._jsonl_path

    @property
    def md_path(self) -> Path | None:
        return self._md_path

    @property
    def session_audio_dir(self) -> Path | None:
        return self._session_audio_dir

    @property
    def dialog_id(self) -> int:
        with self._lock:
            return self._dialog_id

    def _close_wavs_locked(self) -> tuple[str | None, str | None, str | None]:
        mic_name = self._mic_wav_name
        model_name = self._model_wav_name
        ref_name = self._ref_wav_name
        for attr in ("_mic_wav", "_model_wav", "_ref_wav"):
            w = getattr(self, attr)
            if w is not None:
                try:
                    w.close()
                except Exception:
                    pass
                setattr(self, attr, None)
        self._mic_wav_name = None
        self._model_wav_name = None
        self._ref_wav_name = None
        return mic_name, model_name, ref_name

    def close(self) -> None:
        with self._lock:
            self._close_wavs_locked()
            if self._jsonl_fp:
                self._jsonl_fp.flush()
                self._jsonl_fp.close()
                self._jsonl_fp = None
            if self._md_fp:
                self._md_fp.flush()
                self._md_fp.close()
                self._md_fp = None

    def _now_ts(self) -> tuple[str, str, float]:
        now = datetime.now().astimezone()
        return now.isoformat(timespec="milliseconds"), now.strftime("%H:%M:%S"), round(time.monotonic() - self._t0, 3)

    def _write_jsonl_locked(self, event: str, data: dict[str, Any] | None = None) -> str:
        iso_ts, hms, t_rel = self._now_ts()
        if self._jsonl_fp is not None:
            rec = {
                "ts": iso_ts,
                "t_rel": t_rel,
                "dialog_id": self._dialog_id if self._in_dialog else None,
                "event": event,
                "data": data or {},
            }
            self._jsonl_fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
            self._jsonl_fp.flush()
        return hms

    def _write_md(self, text: str) -> None:
        if self._md_fp is not None:
            self._md_fp.write(text)
            self._md_fp.flush()

    def log_event(self, event: str, **data: Any) -> None:
        with self._lock:
            self._write_jsonl_locked(event, data)

    def start_dialog(self, reason: str) -> int:
        with self._lock:
            self._close_wavs_locked()
            self._dialog_id += 1
            self._in_dialog = True
            did = self._dialog_id
            if self._session_audio_dir is not None:
                mic_path = self._session_audio_dir / f"dialog_{did:02d}_mic.wav"
                model_path = self._session_audio_dir / f"dialog_{did:02d}_gemini.wav"
                ref_path = self._session_audio_dir / f"dialog_{did:02d}_ref.wav"
                self._mic_wav = wave.open(str(mic_path), "wb")
                self._mic_wav.setnchannels(1)
                self._mic_wav.setsampwidth(2)
                self._mic_wav.setframerate(16000)
                self._mic_wav_name = mic_path.name

                self._model_wav = wave.open(str(model_path), "wb")
                self._model_wav.setnchannels(1)
                self._model_wav.setsampwidth(2)
                self._model_wav.setframerate(24000)
                self._model_wav_name = model_path.name

                self._ref_wav = wave.open(str(ref_path), "wb")
                self._ref_wav.setnchannels(1)
                self._ref_wav.setsampwidth(2)
                self._ref_wav.setframerate(16000)
                self._ref_wav_name = ref_path.name

            hms = self._write_jsonl_locked("dialog_start", {"reason": reason, "dialog_id": did})
            self._write_md(f"\n## Диалог #{did} ({hms}, триггер: `{reason}`)\n")
            return did

    def end_dialog(
        self,
        reason: str,
        silent: bool,
        duration_sec: float,
        usage_summary: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            did = self._dialog_id
            mic_name, model_name, ref_name = self._close_wavs_locked()
            payload: dict[str, Any] = {
                "dialog_id": did,
                "reason": reason,
                "silent": silent,
                "duration_sec": round(duration_sec, 2),
            }
            if mic_name:
                payload["mic_wav"] = mic_name
            if model_name:
                payload["gemini_wav"] = model_name
            if ref_name:
                payload["ref_wav"] = ref_name
            if usage_summary and usage_summary.get("total_tokens", 0) > 0:
                payload["usage"] = usage_summary
            hms = self._write_jsonl_locked("dialog_end", payload)
            wav_note = f", wav: `{mic_name}` + `{model_name}` + `{ref_name}`" if mic_name and model_name and ref_name else ""
            self._write_md(
                f"- `{hms}` **Конец диалога #{did}:** `{reason}` (silent={silent}, {duration_sec:.1f}с{wav_note})\n"
            )
            if usage_summary and usage_summary.get("total_tokens", 0) > 0:
                self._write_md(
                    f"- `{hms}` **Стоимость диалога #{did}:** "
                    f"in={usage_summary.get('prompt_tokens', 0)} / out={usage_summary.get('response_tokens', 0)} tok, "
                    f"~${usage_summary.get('usd', 0.0):.4f} ≈ {usage_summary.get('rub', 0.0):.2f} ₽\n"
                )
            self._in_dialog = False

    def write_mic_pcm(self, pcm: bytes) -> None:
        if not pcm:
            return
        with self._lock:
            if self._mic_wav is not None:
                self._mic_wav.writeframes(pcm)

    def write_model_pcm(self, pcm: bytes) -> None:
        if not pcm:
            return
        with self._lock:
            if self._model_wav is not None:
                self._model_wav.writeframes(pcm)

    def write_ref_pcm(self, pcm: bytes) -> None:
        if not pcm:
            return
        with self._lock:
            if self._ref_wav is not None:
                self._ref_wav.writeframes(pcm)

    def log_wake(self, raw: str, norm: str, matched: str | None) -> None:
        low = f"{raw} {norm}".lower()
        short_near_miss = (len(norm.split()) <= 4) and any(k in low for k in WAKE_MD_KEYWORDS)
        if not matched and not short_near_miss:
            return
        with self._lock:
            hms = self._write_jsonl_locked("wake", {"raw": raw, "norm": norm, "matched": matched})
            if matched:
                self._write_md(f"- `{hms}` **Wake:** `{matched}` (сырой: «{raw}»)\n")
            else:
                self._write_md(f"- `{hms}` **Wake (близкий промах):** «{raw}» → `{norm}`\n")

    def log_user_turn(self, text: str) -> None:
        clean = text.strip()
        if not clean:
            return
        with self._lock:
            hms = self._write_jsonl_locked("user_turn", {"text": clean})
            self._write_md(f"- `{hms}` **Павел:** {clean}\n")

    def log_model_turn(
        self,
        text: str,
        ttfa_ms: int | None = None,
        audio_sec: float = 0.0,
        echo_rms_max: int | None = None,
        max_gap_ms: int | None = None,
        erle_db: float | None = None,
    ) -> None:
        clean = text.strip()
        with self._lock:
            payload: dict[str, Any] = {
                "text": clean,
                "ttfa_ms": ttfa_ms,
                "audio_sec": round(audio_sec, 2),
            }
            if echo_rms_max is not None:
                payload["echo_rms_max"] = echo_rms_max
            if max_gap_ms is not None:
                payload["max_gap_ms"] = max_gap_ms
            if erle_db is not None:
                payload["erle_db"] = erle_db
            hms = self._write_jsonl_locked("model_turn", payload)
            meta_parts: list[str] = []
            if ttfa_ms is not None:
                meta_parts.append(f"ttfa {ttfa_ms}мс")
            if audio_sec > 0:
                meta_parts.append(f"аудио {audio_sec:.1f}с")
            meta = f" *({', '.join(meta_parts)})*" if meta_parts else ""
            body = clean if clean else "(голосовой ответ без транскрипта)"
            self._write_md(f"- `{hms}` **Gemini{meta}:** {body}\n")

    def log_tool_call(self, name: str, args: dict[str, Any]) -> None:
        with self._lock:
            hms = self._write_jsonl_locked("tool_call", {"name": name, "args": args})
            self._write_md(f"- `{hms}` **Tool:** `{name}({json.dumps(args, ensure_ascii=False)})`\n")

    def log_tool_result(self, name: str, res: dict[str, Any], latency_ms: int) -> None:
        with self._lock:
            hms = self._write_jsonl_locked(
                "tool_result",
                {"name": name, "result": res, "latency_ms": latency_ms},
            )
            self._write_md(
                f"- `{hms}` **Tool result** *({latency_ms}мс)*: `{name}` → `{json.dumps(res, ensure_ascii=False)}`\n"
            )

    def log_music(self, action: str, info: dict[str, Any] | None = None) -> None:
        with self._lock:
            payload = {"action": action, **(info or {})}
            hms = self._write_jsonl_locked("music", payload)
            self._write_md(f"- `{hms}` **Музыка:** `{action}` {json.dumps(info or {}, ensure_ascii=False)}\n")

    def log_button(self, name: str, state: str, code: int | None = None) -> None:
        with self._lock:
            hms = self._write_jsonl_locked("button", {"name": name, "state": state, "code": code})
            if name in ("mic_switch", "action", "playpause"):
                self._write_md(f"- `{hms}` **Кнопка:** `{name}={state}`\n")

    def log_led(self, state: str) -> None:
        with self._lock:
            self._write_jsonl_locked("led", {"state": state})

    def log_local_command(
        self, raw_text: str, cmd: dict[str, Any], result: dict[str, Any] | None = None
    ) -> None:
        with self._lock:
            hms = self._write_jsonl_locked(
                "local_command",
                {"text": raw_text, "cmd": cmd, "result": result or {}},
            )
            self._write_md(
                f"- `{hms}` **Локальная команда (0 ₽):** «{raw_text}» → `{json.dumps(cmd, ensure_ascii=False)}`\n"
            )

    def log_usage(self, usage: dict[str, Any]) -> None:
        with self._lock:
            self._write_jsonl_locked("usage", usage)

    def log_error(self, component: str, message: str) -> None:
        with self._lock:
            hms = self._write_jsonl_locked("error", {"component": component, "message": message})
            self._write_md(f"- `{hms}` **Ошибка [{component}]:** {message}\n")
