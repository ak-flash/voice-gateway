from pathlib import Path

import yaml

from server.core.types import IntentKind
from server.modules.intent import RuleBasedRouter, normalize_text

CORPUS = Path(__file__).resolve().parents[2] / "tests" / "corpus" / "phrases.yaml"


def test_corpus_matches_expected_intents():
    cases = yaml.safe_load(CORPUS.read_text(encoding="utf-8"))
    assert len(cases) >= 15
    router = RuleBasedRouter()
    failures = []
    for case in cases:
        intent = router.classify(case["text"])
        if intent.kind.value != case["intent"]:
            failures.append((case["text"], case["intent"], intent.kind.value, intent.reason))
    assert not failures, failures


def test_music_command_actions():
    r = RuleBasedRouter()
    assert r.classify("пауза").action == "pause"
    assert r.classify("продолжи музыку").action == "resume"
    assert r.classify("следующий трек").action == "next"
    assert r.classify("сделай тише").action == "volume_down"
    assert r.classify("громче").action == "volume_up"
    assert r.classify("выключи музыку").action == "stop"


def test_music_search_extracts_query():
    r = RuleBasedRouter()
    i = r.classify("включи песню группы кино")
    assert i.kind == IntentKind.MUSIC_SEARCH
    assert "кино" in i.query
    i2 = r.classify("поставь что-нибудь из джаза")
    assert i2.kind == IntentKind.MUSIC_SEARCH
    assert "джаз" in i2.query
    assert r.classify("включи мою волну").kind == IntentKind.MUSIC_SEARCH


def test_ha_does_not_steal_music():
    r = RuleBasedRouter()
    assert r.classify("включи свет в спальне").kind == IntentKind.HOME_ASSISTANT
    assert r.classify("какая температура в детской").kind == IntentKind.HOME_ASSISTANT
    assert r.classify("включи музыку").kind == IntentKind.MUSIC_SEARCH


def test_unknown_and_cascade():
    r = RuleBasedRouter()
    u = r.classify("абракадабра")
    assert u.kind == IntentKind.UNKNOWN
    # LLM выключен — остаётся unknown
    assert r.classify_with_cascade("абракадабра", llm_enabled=False).kind == IntentKind.UNKNOWN
    # LLM включён — general с пометкой external
    c = r.classify_with_cascade("абракадабра", llm_enabled=True)
    assert c.kind == IntentKind.GENERAL_QUERY and c.external is True
    assert "ушло наружу" in c.reason
    # HA-промах
    miss = r.classify_with_cascade("включи свет", llm_enabled=False, ha_miss=True)
    assert miss.kind == IntentKind.UNKNOWN
    miss_llm = r.classify_with_cascade("включи свет", llm_enabled=True, ha_miss=True)
    assert miss_llm.kind == IntentKind.GENERAL_QUERY and miss_llm.external
    miss_nofb = r.classify_with_cascade(
        "включи свет", llm_enabled=True, ha_miss=True, fallback_general_on_ha_miss=False
    )
    assert miss_nofb.kind == IntentKind.UNKNOWN


def test_negative_and_empty_phrases():
    r = RuleBasedRouter()
    for text in ("", "   ", "!!!", "доброе утро", "стоп", "привет"):
        i = r.classify(text)
        assert i.kind in (IntentKind.UNKNOWN, IntentKind.GENERAL_QUERY)
    assert r.stats.total >= 6


def test_normalize_text():
    assert normalize_text("  Ёжик, ПРИВЕТ!  ") == "ежик привет"


def test_music_20_phrases():
    phrases = [
        "пауза", "поставь на паузу", "продолжи музыку", "сними с паузы", "следующий трек",
        "дальше", "пропусти трек", "предыдущий трек", "выключи музыку", "останови музыку",
        "тише", "потише", "громче", "погромче", "прибавь громкость",
        "лайк", "поставь лайк", "включи музыку", "включи мою волну", "включи песню группы кино",
        "включи радио маяк", "поставь песню алиса", "включи джаз", "поставь что-нибудь из рока",
    ]
    r = RuleBasedRouter()
    assert len(phrases) == 24
    for p in phrases:
        i = r.classify(p)
        assert i.kind in (IntentKind.LOCAL_MUSIC_COMMAND, IntentKind.MUSIC_SEARCH), (p, i)
        assert i.kind != IntentKind.HOME_ASSISTANT


def test_cascade_10_phrases():
    r = RuleBasedRouter()
    unknown_phrases = [
        "абракадабра", "доброе утро", "привет", "спасибо", "как дела",
        "расскажи анекдот", "включи что-нибудь", "сделай хорошо", "позвони маме", "который час",
    ]
    # При включённом внешнем LLM неуверенные фразы уходят в general с пометкой.
    for p in unknown_phrases:
        intent = r.classify_with_cascade(p, llm_enabled=True)
        if intent.kind == IntentKind.GENERAL_QUERY and intent.external:
            assert "ушло наружу" in intent.reason
        else:
            # фразы, распознанные правилами, остаются локальными; unknown при LLM → general
            assert intent.kind in (IntentKind.GENERAL_QUERY, IntentKind.UNKNOWN)
    # HA miss: 10 команд → уточнение без LLM, general с LLM
    ha_phrases = [
        "включи свет в спальне", "выключи свет на кухне", "закрой шторы", "включи кондиционер",
        "выключи телевизор", "поставь яркость 50", "активируй сцену", "какая температура",
        "выключи розетку", "открой жалюзи",
    ]
    for p in ha_phrases:
        clear = r.classify_with_cascade(p, llm_enabled=False, ha_miss=True)
        assert clear.kind == IntentKind.UNKNOWN and not clear.external and "уточнение" in clear.reason
        ext = r.classify_with_cascade(p, llm_enabled=True, ha_miss=True)
        assert ext.kind == IntentKind.GENERAL_QUERY and ext.external and "ушло наружу" in ext.reason
