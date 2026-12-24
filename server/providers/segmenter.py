from __future__ import annotations

"""Сегментатор стрима LLM в предложения для раннего TTS."""

import re

_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+")
_BOUNDARY = re.compile(r"[.!?…\n]")


class SentenceSegmenter:
    """Накапливает дельты LLM и отдаёт готовые фразы для TTS.

    Режет по `. ! ? …`/переводу строки; слишком длинные куски — по запятой/пробелу
    (лимит max_chars), чтобы TTS не ждал весь ответ.
    """

    def __init__(self, *, max_chars: int = 180, min_chars: int = 2):
        self.max_chars = max(16, int(max_chars))
        self.min_chars = max(1, int(min_chars))
        self._buf = ""

    def feed(self, delta: str) -> list[str]:
        if delta:
            self._buf += delta
        return self._drain(flush=False)

    def flush(self) -> list[str]:
        return self._drain(flush=True)

    def _drain(self, *, flush: bool) -> list[str]:
        out: list[str] = []
        while True:
            self._buf = self._buf.lstrip()
            if not self._buf:
                break
            cut = self._find_boundary()
            if cut is None:
                if len(self._buf) > self.max_chars:
                    cut = self._hard_cut()
                elif flush:
                    cut = len(self._buf)
                else:
                    break
            segment = self._buf[:cut].strip()
            self._buf = self._buf[cut:]
            if len(segment) >= self.min_chars:
                out.append(segment)
        return out

    def _find_boundary(self) -> int | None:
        # Ищем конец предложения, после которого есть пробел/перевод строки.
        for m in _BOUNDARY.finditer(self._buf):
            end = m.end()
            if m.group(0) == "\n":
                return end
            if end >= len(self._buf):
                return None  # ждём продолжения/пробела после знака
            if self._buf[end].isspace():
                return end
        return None

    def _hard_cut(self) -> int:
        window = self._buf[: self.max_chars + 1]
        for sep in ("\n", ",", ";", ":", " "):
            idx = window.rfind(sep)
            if idx >= self.max_chars // 3:
                return idx + (1 if sep != " " else 0)
        return self.max_chars
