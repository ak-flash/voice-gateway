import json
import logging
import threading
import time
from pathlib import Path
from typing import Callable, Sequence

from vosk import KaldiRecognizer, Model, SetLogLevel

log = logging.getLogger("wakeword")

BARGE_IN_PHRASES = (
    "окей гугл",
    "привет гугл",
    "хей гугл",
    "слушай гугл",
    "эй гугл",
    "стоп",
    "хватит",
    "подожди",
    "замолчи",
)

MUSIC_SHORT_WAKES = frozenset(("окей", "гугл"))


def normalize_wake_text(text: str) -> str:
    """Normalize ASR output so split/variant forms like 'о кей гугл' match reliably."""
    norm = " ".join(text.lower().replace("ё", "е").split())
    if not norm:
        return ""
    replacements = (
        ("о кей", "окей"),
        ("ок гугл", "окей гугл"),
        ("окей угол", "окей гугл"),
        ("привет угол", "привет гугл"),
        ("окей губы", "окей гугл"),
        ("привет губы", "привет гугл"),
        ("окей кукл", "окей гугл"),
        ("google", "гугл"),
        ("гугол", "гугл"),
        ("гугла", "гугл"),
        ("хэй", "хей"),
    )
    for src, dst in replacements:
        norm = norm.replace(src, dst)
    return " ".join(norm.split())


_WAKE_PREFIXES = (
    "окей гугл",
    "привет гугл",
    "хей гугл",
    "слушай гугл",
    "эй гугл",
    "гугл",
)

_VOL_DOWN_PHRASES = frozenset((
    "тише",
    "потише",
    "сделай тише",
    "сделай потише",
    "чуть тише",
    "немного тише",
    "убавь звук",
    "убавь громкость",
    "уменьши громкость",
))
_VOL_UP_PHRASES = frozenset((
    "громче",
    "погромче",
    "сделай громче",
    "сделай погромче",
    "чуть громче",
    "немного громче",
    "прибавь звук",
    "прибавь громкость",
    "увеличь громкость",
))
_PAUSE_PHRASES = frozenset((
    "пауза",
    "на паузу",
    "поставь на паузу",
    "поставь паузу",
    "приостанови",
    "приостанови музыку",
))
_RESUME_PHRASES = frozenset((
    "продолжи",
    "продолжай",
    "продолжи музыку",
    "сними с паузы",
    "возобнови",
    "возобнови музыку",
    "играй дальше",
))
_NEXT_PHRASES = frozenset((
    "следующий",
    "следующий трек",
    "следующая",
    "следующая песня",
    "дальше",
    "пропусти",
    "пропусти трек",
    "переключи",
    "переключи трек",
    "другой трек",
))
_STOP_ALWAYS_PHRASES = frozenset((
    "выключи музыку",
    "останови музыку",
    "отключи музыку",
    "убери музыку",
    "стоп музыка",
    "музыка стоп",
))
_STOP_MUSIC_ACTIVE_PHRASES = frozenset((
    "стоп",
    "хватит",
    "выключись",
    "выключи",
    "замолчи",
))
_LIKE_PHRASES = frozenset((
    "лайк",
    "поставь лайк",
    "мне нравится",
    "нравится трек",
    "нравится песня",
    "добавь в любимые",
    "сохрани трек",
))
_PLAY_WAVE_PHRASES = frozenset((
    "включи музыку",
    "включи мою волну",
    "моя волна",
    "запусти музыку",
    "запусти мою волну",
    "поставь музыку",
))

_LOCAL_CMD_FIRST_PREFIXES = (
    "тиш",
    "потиш",
    "сдела",
    "убав",
    "уменьш",
    "чуть",
    "немного",
    "гром",
    "погром",
    "прибав",
    "увелич",
    "пауз",
    "на",
    "постав",
    "приостан",
    "продолж",
    "сним",
    "возобн",
    "игра",
    "след",
    "дальш",
    "пропуст",
    "переключ",
    "друг",
    "выключ",
    "останов",
    "отключ",
    "убер",
    "стоп",
    "музык",
    "хват",
    "замолч",
    "лайк",
    "мне",
    "нрав",
    "добав",
    "сохран",
    "включ",
    "моя",
    "мою",
    "запуст",
)

_RU_TENS = {
    "десять": 10,
    "двадцать": 20,
    "тридцать": 30,
    "сорок": 40,
    "пятьдесят": 50,
    "шестьдесят": 60,
    "семьдесят": 70,
    "восемьдесят": 80,
    "девяносто": 90,
}
_RU_ONES = {
    "ноль": 0,
    "один": 1,
    "два": 2,
    "три": 3,
    "четыре": 4,
    "пять": 5,
    "шесть": 6,
    "семь": 7,
    "восемь": 8,
    "девять": 9,
}
_RU_TEENS = {
    "одиннадцать": 11,
    "двенадцать": 12,
    "тринадцать": 13,
    "четырнадцать": 14,
    "пятнадцать": 15,
    "шестнадцать": 16,
    "семнадцать": 17,
    "восемнадцать": 18,
    "девятнадцать": 19,
}


def strip_leading_wake(norm: str) -> str:
    """Strip leading wake-word residue when wake-word and command were spoken in one breath."""
    s = " ".join(norm.split())
    while s:
        stripped = False
        for pref in _WAKE_PREFIXES:
            if s == pref:
                return ""
            if s.startswith(pref + " "):
                s = s[len(pref) + 1 :].strip()
                stripped = True
                break
        if not stripped:
            break
    return s


def _parse_ru_volume_number(tokens: list[str]) -> int | None:
    if not tokens:
        return None
    if len(tokens) == 1 and tokens[0].isdigit():
        return int(tokens[0])
    if len(tokens) == 1:
        w = tokens[0]
        if w in _RU_TENS:
            return _RU_TENS[w]
        if w in _RU_TEENS:
            return _RU_TEENS[w]
        if w in _RU_ONES:
            return _RU_ONES[w]
        return None
    if len(tokens) == 2 and tokens[0] in _RU_TENS and tokens[1] in _RU_ONES:
        return _RU_TENS[tokens[0]] + _RU_ONES[tokens[1]]
    return None


def parse_local_command(
    text: str,
    *,
    is_final: bool,
    music_playing: bool,
    music_active: bool = False,
) -> dict | None:
    """Match short offline music/volume commands; returns None to escalate to Gemini."""
    norm = strip_leading_wake(normalize_wake_text(text))
    if not norm:
        return None
    words = norm.split()
    if len(words) > 5:
        return None

    if norm in _VOL_DOWN_PHRASES:
        return {"action": "volume", "delta": -10}
    if norm in _VOL_UP_PHRASES:
        return {"action": "volume", "delta": 10}
    if norm in _PAUSE_PHRASES:
        return {"action": "music", "cmd": "pause"}
    if norm in _RESUME_PHRASES:
        return {"action": "music", "cmd": "resume"}
    if norm in _NEXT_PHRASES:
        return {"action": "music", "cmd": "next"}
    if norm in _STOP_ALWAYS_PHRASES or ((music_playing or music_active) and norm in _STOP_MUSIC_ACTIVE_PHRASES):
        return {"action": "music", "cmd": "stop"}
    if (music_playing or music_active) and norm in _LIKE_PHRASES:
        return {"action": "music", "cmd": "like"}

    if not is_final:
        return None

    if norm in _PLAY_WAVE_PHRASES:
        return {"action": "music", "cmd": "play", "query": "моя волна"}

    vol_tokens: list[str] | None = None
    if words[0] == "громкость" and len(words) >= 2:
        vol_tokens = words[1:]
    elif len(words) >= 3 and words[0] in ("поставь", "сделай") and words[1] == "громкость":
        vol_tokens = words[2:]
    if vol_tokens:
        if vol_tokens[-1] in ("процентов", "процент", "процента"):
            vol_tokens = vol_tokens[:-1]
        num = _parse_ru_volume_number(vol_tokens)
        if num is not None:
            return {"action": "volume", "percent": max(10, min(90, num))}

    return None


def could_be_local_command_prefix(text: str) -> bool:
    """Return False immediately if the first non-wake word cannot start a local command."""
    norm = strip_leading_wake(normalize_wake_text(text))
    if not norm:
        return True
    first = norm.split()[0]
    return any(first.startswith(pref) for pref in _LOCAL_CMD_FIRST_PREFIXES)


class WakeWordDetector:
    """Offline Russian wake-word and voice barge-in spotter using open-vocabulary Vosk."""

    def __init__(
        self,
        model_dir: str | Path,
        phrases: list[str],
        cooldown_sec: float = 2.0,
        on_heard: Callable[[str, str, str | None], None] | None = None,
    ):
        SetLogLevel(-1)
        self._model_dir = Path(model_dir)
        if not self._model_dir.is_dir():
            raise FileNotFoundError(f"Vosk model directory not found: {self._model_dir}")
        self._phrases = [normalize_wake_text(p) for p in phrases if normalize_wake_text(p)]
        if not self._phrases:
            raise ValueError("Wake-word phrase list must not be empty")
        self._cooldown_sec = cooldown_sec
        self._on_heard = on_heard
        self._cooldown_until = 0.0
        self._prev_norm = ""
        self._prev_ts = 0.0
        self._lock = threading.Lock()
        self._model = Model(str(self._model_dir))
        self._rec = KaldiRecognizer(self._model, 16000)
        log.info("[wakeword] loaded open-vocab model=%s phrases=%s", self._model_dir.name, self._phrases)

    @property
    def phrases(self) -> list[str]:
        return list(self._phrases)

    def reset(self, cooldown_sec: float | None = None) -> None:
        cd = self._cooldown_sec if cooldown_sec is None else cooldown_sec
        with self._lock:
            self._rec.Reset()
            self._cooldown_until = time.monotonic() + cd
            self._prev_norm = ""
            self._prev_ts = 0.0

    @staticmethod
    def _match_from(norm_text: str, phrases: Sequence[str]) -> str | None:
        for phrase in phrases:
            if phrase in norm_text:
                return phrase
        return None

    def _match(self, norm_text: str) -> str | None:
        return self._match_from(norm_text, self._phrases)

    def feed_phrases(
        self,
        pcm_16k: bytes,
        phrases: Sequence[str],
        *,
        notify_heard: bool = True,
        cooldown_sec: float | None = None,
        music_playing: bool = False,
    ) -> str | None:
        if not pcm_16k:
            return None
        cd = self._cooldown_sec if cooldown_sec is None else cooldown_sec
        heard_cb: tuple[str, str, str | None] | None = None
        matched: str | None = None
        with self._lock:
            now = time.monotonic()
            if now < self._cooldown_until:
                return None
            if self._rec.AcceptWaveform(pcm_16k):
                raw = json.loads(self._rec.Result()).get("text", "").strip().lower()
                if raw:
                    norm = normalize_wake_text(raw)
                    matched = self._match_from(norm, phrases)
                    if not matched and self._prev_norm and (now - self._prev_ts) <= 2.2:
                        stitched = normalize_wake_text(f"{self._prev_norm} {norm}")
                        matched = self._match_from(stitched, phrases)
                        if matched:
                            norm = stitched
                    if not matched and music_playing and norm in MUSIC_SHORT_WAKES:
                        matched = "окей гугл"
                    if notify_heard and matched:
                        log.info("[wakeword] matched: %s (norm=%s)", matched, norm)
                        heard_cb = (raw, norm, matched)
                    if matched:
                        self._rec.Reset()
                        self._cooldown_until = now + cd
                        self._prev_norm = ""
                        self._prev_ts = 0.0
                    elif len(norm.split()) <= 3:
                        self._prev_norm = norm
                        self._prev_ts = now
                    else:
                        self._prev_norm = ""
                        self._prev_ts = 0.0
            else:
                raw = json.loads(self._rec.PartialResult()).get("partial", "").strip().lower()
                if raw:
                    norm = normalize_wake_text(raw)
                    matched = self._match_from(norm, phrases)
                    if not matched and self._prev_norm and (now - self._prev_ts) <= 2.2:
                        stitched = normalize_wake_text(f"{self._prev_norm} {norm}")
                        matched = self._match_from(stitched, phrases)
                        if matched:
                            norm = stitched
                    if not matched and music_playing and norm == "гугл":
                        matched = "окей гугл"
                    if matched:
                        log.info("[wakeword] partial match: %s (norm=%s match=%s)", raw, norm, matched)
                        if notify_heard:
                            heard_cb = (raw, norm, matched)
                        self._rec.Reset()
                        self._cooldown_until = now + cd
                        self._prev_norm = ""
                        self._prev_ts = 0.0

        if heard_cb and self._on_heard:
            try:
                self._on_heard(*heard_cb)
            except Exception:
                log.exception("[wakeword] on_heard callback failed")
        return matched

    def feed(self, pcm_16k: bytes, *, music_playing: bool = False) -> str | None:
        return self.feed_phrases(pcm_16k, self._phrases, notify_heard=True, music_playing=music_playing)

    def feed_barge_in(self, pcm_16k: bytes) -> str | None:
        return self.feed_phrases(pcm_16k, BARGE_IN_PHRASES, notify_heard=False, cooldown_sec=1.2)

    def feed_text(self, pcm_16k: bytes) -> tuple[str, bool]:
        """Feed 16kHz PCM and return (normalized_text, is_final) for local command detection."""
        if not pcm_16k:
            return "", False
        with self._lock:
            if time.monotonic() < self._cooldown_until:
                return "", False
            if self._rec.AcceptWaveform(pcm_16k):
                raw = json.loads(self._rec.Result()).get("text", "").strip().lower()
                return normalize_wake_text(raw), True
            raw = json.loads(self._rec.PartialResult()).get("partial", "").strip().lower()
            return normalize_wake_text(raw), False
