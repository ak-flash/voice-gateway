from __future__ import annotations

import re
from dataclasses import dataclass

from server.core.types import Intent, IntentKind

_VERB_RE = re.compile(r"^(включи|включить|поставь|поставить|запусти|запустить|выключи|выключить|"
                      r"открой|закрой|сделай|установи|установить|активируй|переключи|убавь|прибавь)\s+(.*)$")

_MUSIC_WORDS = ("музык", "песн", "трек", "альбом", "исполнител", "групп", "радио", "волн",
                "плейлист", "джаз", "рок", "поп", "классик", "что-нибудь из")
_HA_WORDS = ("свет", "ламп", "яркост", "температур", "кондиционер", "климат", "штор", "жалюзи",
             "сцен", "телевизор", "розетк", "вентилятор", "обогревател", "чайник", "пылесос",
             "влажност", "датчик", "дверь", "замок", "сигнализац", "охран", "ворота", "полотенцесушител",
             "утюг", "кофеварк", "вытяжк", "коврик", "гирлянд")
_HA_QUESTION_PREFIXES = ("какая температура", "какой свет", "какая влажность", "открыта ли", "закрыта ли",
                         "включен ли", "выключен ли", "какой режим")
_MUSIC_CMDS: dict[str, tuple[str, str]] = {
    "пауза": ("pause", ""),
    "на паузу": ("pause", ""),
    "поставь на паузу": ("pause", ""),
    "поставь паузу": ("pause", ""),
    "приостанови": ("pause", ""),
    "приостанови музыку": ("pause", ""),
    "продолжи": ("resume", ""),
    "продолжай": ("resume", ""),
    "продолжи музыку": ("resume", ""),
    "сними с паузы": ("resume", ""),
    "возобнови": ("resume", ""),
    "возобнови музыку": ("resume", ""),
    "играй дальше": ("resume", ""),
    "следующий": ("next", ""),
    "следующий трек": ("next", ""),
    "следующая": ("next", ""),
    "следующая песня": ("next", ""),
    "дальше": ("next", ""),
    "пропусти": ("next", ""),
    "пропусти трек": ("next", ""),
    "переключи": ("next", ""),
    "переключи трек": ("next", ""),
    "другой трек": ("next", ""),
    "предыдущий": ("prev", ""),
    "предыдущий трек": ("prev", ""),
    "назад": ("prev", ""),
    "выключи музыку": ("stop", ""),
    "останови музыку": ("stop", ""),
    "отключи музыку": ("stop", ""),
    "убери музыку": ("stop", ""),
    "стоп музыка": ("stop", ""),
    "музыка стоп": ("stop", ""),
    "тише": ("volume_down", ""),
    "потише": ("volume_down", ""),
    "сделай тише": ("volume_down", ""),
    "сделай потише": ("volume_down", ""),
    "чуть тише": ("volume_down", ""),
    "немного тише": ("volume_down", ""),
    "убавь звук": ("volume_down", ""),
    "убавь громкость": ("volume_down", ""),
    "уменьши громкость": ("volume_down", ""),
    "громче": ("volume_up", ""),
    "погромче": ("volume_up", ""),
    "сделай громче": ("volume_up", ""),
    "сделай погромче": ("volume_up", ""),
    "чуть громче": ("volume_up", ""),
    "немного громче": ("volume_up", ""),
    "прибавь звук": ("volume_up", ""),
    "прибавь громкость": ("volume_up", ""),
    "увеличь громкость": ("volume_up", ""),
    "лайк": ("like", ""),
    "поставь лайк": ("like", ""),
    "мне нравится": ("like", ""),
    "включи музыку": ("wave", ""),
    "включи мою волну": ("wave", ""),
    "моя волна": ("wave", ""),
    "запусти музыку": ("wave", ""),
    "запусти мою волну": ("wave", ""),
    "поставь музыку": ("wave", ""),
}
_GENERAL_PREFIXES = ("почему", "как", "что", "кто", "где", "когда", "сколько", "расскажи", "объясни",
                     "чем", "зачем", "какой", "какая", "какие", "какое", "переведи", "что такое",
                     "что значит", "бывает ли", "можно ли")
_GENERAL_WORDS = ("столица", "президент", "умножить", "разделить", "плюс", "минус", "факт",
                  "история", "погода", "курс", "расстояние", "население", "год рождения", "смысл")


def normalize_text(text: str) -> str:
    t = (text or "").lower().replace("ё", "е")
    t = re.sub(r"[^\w\s\-]", " ", t)
    return " ".join(t.split())


@dataclass
class RouterStats:
    total: int = 0
    by_kind: dict[str, int] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.by_kind is None:
            self.by_kind = {}

    def record(self, kind: IntentKind) -> None:
        self.total += 1
        self.by_kind[kind.value] = self.by_kind.get(kind.value, 0) + 1


class RuleBasedRouter:
    """Rule-based intent-router: музыка/громкость → HA → general → unknown."""

    def __init__(self):
        self.stats = RouterStats()

    def classify(self, text: str) -> Intent:
        raw = (text or "").strip()
        norm = normalize_text(raw)
        intent = self._classify_norm(raw, norm)
        self.stats.record(intent.kind)
        return intent

    def _classify_norm(self, raw: str, norm: str) -> Intent:
        if not norm:
            return Intent(IntentKind.UNKNOWN, raw, confidence=0.0, reason="пустая фраза")

        # 1. Прямые музыкальные команды
        if norm in _MUSIC_CMDS:
            action, value = _MUSIC_CMDS[norm]
            if action == "wave":
                return Intent(IntentKind.MUSIC_SEARCH, raw, query="моя волна", action="wave",
                              confidence=0.95, reason="моя волна")
            return Intent(IntentKind.LOCAL_MUSIC_COMMAND, raw, action=action, value=value,
                          confidence=1.0, reason=f"музыкальная команда: {action}")

        # 2. Поиск/волна/радио
        if "моя волна" in norm or "мою волну" in norm or norm in ("включи музыку", "запусти музыку", "поставь музыку"):
            return Intent(IntentKind.MUSIC_SEARCH, raw, query="моя волна", action="wave",
                          confidence=0.95, reason="моя волна")
        if norm.startswith(("включи радио", "поставь радио", "запусти радио", "включи станцию")):
            query = re.sub(r"^(включи|поставь|запусти)\s+(радио|станцию)\s*", "", norm).strip()
            return Intent(IntentKind.MUSIC_SEARCH, raw, query=query or "радио", action="radio",
                          confidence=0.9, reason="радио")
        m = _VERB_RE.match(norm)
        if m:
            rest = m.group(2).strip()
            if any(w in rest for w in _MUSIC_WORDS):
                query = re.sub(r"^(песню|песни|трек|музыку|композицию|что-нибудь)\s+", "", rest).strip()
                query = re.sub(r"^(группы|исполнителя|в исполнении)\s+", "", query).strip()
                if rest.startswith("моя волна") or "мою волну" in rest:
                    return Intent(IntentKind.MUSIC_SEARCH, raw, query="моя волна", action="wave",
                                  confidence=0.9, reason="моя волна")
                return Intent(IntentKind.MUSIC_SEARCH, raw, query=query or rest,
                              confidence=0.85, reason="музыкальный поиск")
        if any(w in norm for w in ("включи песню", "поставь песню", "включи трек", "поставь трек")):
            return Intent(IntentKind.MUSIC_SEARCH, raw, query=norm, confidence=0.8, reason="музыкальный поиск")
        # «стоп»/«хватит» без музыки — общий/неизвестно, не команда музыки

        # 3. Home Assistant
        if norm.startswith(_HA_QUESTION_PREFIXES) or any(w in norm for w in _HA_WORDS):
            # если это явно вопрос про факт/общее, но с словом «свет» — всё равно HA (свет в доме)
            return Intent(IntentKind.HOME_ASSISTANT, raw, query=raw, confidence=0.85, reason="HA-паттерн")
        if m and any(w in m.group(2) for w in _HA_WORDS):
            return Intent(IntentKind.HOME_ASSISTANT, raw, query=raw, confidence=0.85, reason="HA-команда")

        # 4. Общие вопросы
        if raw.endswith("?") or norm.startswith(_GENERAL_PREFIXES) or any(w in norm for w in _GENERAL_WORDS):
            return Intent(IntentKind.GENERAL_QUERY, raw, query=raw, confidence=0.8, reason="общий вопрос")

        return Intent(IntentKind.UNKNOWN, raw, query=raw, confidence=0.0, reason="не распознано правилами")

    def classify_with_cascade(
        self,
        text: str,
        *,
        llm_enabled: bool,
        ha_miss: bool = False,
        fallback_general_on_ha_miss: bool = True,
    ) -> Intent:
        """Каскад: при промахе правил/HA FC — general (с пометкой наружу) или уточнение."""
        if ha_miss:
            if llm_enabled and fallback_general_on_ha_miss:
                return Intent(
                    IntentKind.GENERAL_QUERY, text, query=text, confidence=0.4, external=True,
                    reason="HA FC miss → general (ушло наружу)",
                )
            return Intent(IntentKind.UNKNOWN, text, query=text, confidence=0.2,
                          reason="HA FC miss → уточнение")
        intent = self.classify(text)
        if intent.kind == IntentKind.UNKNOWN and llm_enabled:
            return Intent(
                IntentKind.GENERAL_QUERY, text, query=text, confidence=0.4, external=True,
                reason="правила не уверены → general (ушло наружу)",
            )
        return intent
