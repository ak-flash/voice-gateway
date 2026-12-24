from __future__ import annotations

"""Vosk ASR baseline/offline test provider.

Используется для сравнения с GigaAM v4 (docs/asr-benchmark.md) и для локального
end-to-end тестирования gateway без сборки GigaEdge SDK (`GIGAEDGE_HOST_MODE=vosk`).
В production-контуре MVP основным ASR остаётся GigaAM v4 в giga-edge-host.
"""
import json
import logging
import time
import wave
from pathlib import Path
from typing import Any, Sequence

log = logging.getLogger("vosk-asr")


class VoskUnavailableError(RuntimeError):
    """Vosk не установлен или не удалось загрузить модель."""


def normalize_ru(text: str) -> str:
    return " ".join((text or "").lower().replace("ё", "е").split())


def _import_vosk() -> Any:
    try:
        import vosk  # type: ignore
    except Exception as exc:  # pragma: no cover - зависит от окружения
        raise VoskUnavailableError(
            "Vosk не установлен: выполните `pip install -r server/requirements.txt` "
            "и скачайте модель vosk-model-small-ru-0.22"
        ) from exc
    return vosk


class VoskAsr:
    """Обёртка над Vosk: потоковое распознавание PCM16 16 кГц моно и WAV-файлов."""

    def __init__(
        self,
        model_dir: str | Path,
        *,
        sample_rate: int = 16000,
        wake_words: Sequence[str] = (),
        log_level: int = -1,
    ):
        self.model_dir = Path(model_dir)
        if not self.model_dir.is_dir():
            raise FileNotFoundError(
                f"модель Vosk не найдена: {self.model_dir} "
                "(скачайте vosk-model-small-ru-0.22 в models/)"
            )
        vosk = _import_vosk()
        try:
            vosk.SetLogLevel(log_level)
        except Exception:
            pass
        self._vosk = vosk
        self.sample_rate = int(sample_rate)
        self.wake_words = [normalize_ru(w) for w in wake_words if normalize_ru(w)]
        self.model = vosk.Model(str(self.model_dir))
        log.info("Vosk модель загружена: %s (wake_words=%s)", self.model_dir, self.wake_words or "<any>")

    # ----- streaming primitives (используются VoskHost) -----
    def new_recognizer(self) -> Any:
        return self._vosk.KaldiRecognizer(self.model, self.sample_rate)

    def accept(self, rec: Any, pcm16: bytes) -> str | None:
        if not pcm16:
            return None
        if rec.AcceptWaveform(pcm16):
            text = self._result_text(rec.Result())
            return text or None
        return None

    def finalize(self, rec: Any) -> str:
        return self._result_text(rec.FinalResult())

    @staticmethod
    def _result_text(raw: str) -> str:
        try:
            return str(json.loads(raw).get("text", "")).strip()
        except Exception:
            return ""

    # ----- one-shot helpers -----
    def transcribe_pcm16(self, pcm16: bytes) -> str:
        usable = len(pcm16) - (len(pcm16) % 2)
        if usable <= 0:
            return ""
        rec = self.new_recognizer()
        parts: list[str] = []
        chunk_bytes = max(2, self.sample_rate * 2 // 4)  # 0.25 c
        for off in range(0, usable, chunk_bytes):
            text = self.accept(rec, pcm16[off : off + chunk_bytes])
            if text:
                parts.append(text)
        tail = self.finalize(rec)
        if tail:
            parts.append(tail)
        return " ".join(p for p in parts if p).strip()

    def transcribe_wav(self, path: str | Path) -> str:
        with wave.open(str(path), "rb") as w:
            if w.getnchannels() != 1 or w.getsampwidth() != 2 or w.getframerate() != self.sample_rate:
                raise ValueError(
                    f"{path}: нужен WAV {self.sample_rate} Гц моно PCM16 "
                    f"(получено {w.getframerate()} Гц, {w.getnchannels()} ch, {w.getsampwidth() * 8} bit)"
                )
            pcm = w.readframes(w.getnframes())
        return self.transcribe_pcm16(pcm)

    def filter_wake(self, text: str) -> str:
        """Вернуть текст команды после wake word (или None, если wake word не найден)."""
        norm = normalize_ru(text)
        if not norm:
            return ""
        if not self.wake_words:
            return text.strip()
        for wake in self.wake_words:
            idx = norm.find(wake)
            if idx >= 0:
                # Отрезаем всё до конца wake word в нормализованном тексте,
                # сохраняя регистр/пунктуацию хвоста из исходной строки.
                tail = norm[idx + len(wake) :].strip(" ,.!?-")
                return tail
        return ""


def word_error_rate(reference: str, hypothesis: str) -> float:
    """WER по нормализованным словам (нормализация: lower, ё→е, пробелы)."""
    ref = normalize_ru(reference).split()
    hyp = normalize_ru(hypothesis).split()
    if not ref:
        return 0.0 if not hyp else 1.0
    prev = list(range(len(hyp) + 1))
    for i, rw in enumerate(ref, 1):
        cur = [i] + [0] * len(hyp)
        for j, hw in enumerate(hyp, 1):
            cur[j] = min(
                prev[j] + 1,
                cur[j - 1] + 1,
                prev[j - 1] + (rw != hw),
            )
        prev = cur
    return prev[-1] / len(ref)


def benchmark_wavs(model_dir: str | Path, paths: Sequence[str | Path]) -> list[dict[str, Any]]:
    """Распознать WAV-файлы и вернуть метрики latency/RTF для бенчмарка.

    Если рядом с WAV есть одноимённый .txt с эталонной фразой, добавляется WER.
    """
    asr = VoskAsr(model_dir)
    rows: list[dict[str, Any]] = []
    for p in paths:
        p = Path(p)
        with wave.open(str(p), "rb") as w:
            audio_s = w.getnframes() / float(w.getframerate() or 1)
        t0 = time.perf_counter()
        try:
            text = asr.transcribe_wav(p)
            error = ""
        except Exception as exc:
            text = ""
            error = f"{type(exc).__name__}: {exc}"
        elapsed = time.perf_counter() - t0
        row: dict[str, Any] = {
            "file": str(p),
            "audio_s": round(audio_s, 3),
            "elapsed_s": round(elapsed, 3),
            "latency_ms": round(elapsed * 1000.0, 1),
            "rtf": round(elapsed / audio_s, 3) if audio_s > 0 else 0.0,
            "text": text,
            "error": error,
        }
        ref_path = p.with_suffix(".txt")
        if ref_path.is_file():
            row["wer"] = round(word_error_rate(ref_path.read_text(encoding="utf-8"), text), 4)
        rows.append(row)
    return rows
