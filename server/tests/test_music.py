import pytest

from server.core.types import Intent, IntentKind, ModuleState
from server.modules.yandex_music import YandexMusicModule


class FakePlayer:
    def __init__(self, fail=None):
        self.calls = []
        self.playing = False
        self.fail = fail

    async def play(self, query=""):
        self.calls.append(("play", query))
        if self.fail:
            raise self.fail
        self.playing = True
        return {"ok": True, "track": f"Трек по {query}"}

    async def play_radio(self, station=""):
        self.calls.append(("radio", station))
        return {"ok": True, "station": station or "Европа Плюс"}

    async def pause(self):
        self.calls.append(("pause",))
        return {"ok": True}

    async def resume(self):
        self.calls.append(("resume",))
        return {"ok": True}

    async def next_track(self):
        self.calls.append(("next",))
        return {"ok": True}

    async def stop(self):
        self.calls.append(("stop",))
        return {"ok": True}

    async def like_current(self):
        self.calls.append(("like",))
        return {"ok": True, "liked": "x"}


async def test_disabled_without_token():
    m = YandexMusicModule(token="", enabled=True)
    await m.setup()
    await m.start()
    assert m.state == ModuleState.DISABLED
    res = await m.handle_intent(Intent(IntentKind.LOCAL_MUSIC_COMMAND, "пауза", action="pause"))
    assert res["ok"] is False and "токен" in res["text"]
    # громкость работает даже без музыки
    vol = await m.handle_intent(Intent(IntentKind.LOCAL_MUSIC_COMMAND, "громче", action="volume_up"))
    assert vol == {"ok": True, "action": "volume", "delta": 5, "text": "Громкость изменена"}


async def test_disabled_flag():
    m = YandexMusicModule(token="secret-token-123456", enabled=False, player=FakePlayer())
    await m.setup()
    await m.start()
    assert m.state == ModuleState.DISABLED
    assert "secret-token" not in m.health().detail


async def test_commands_success_and_masking():
    p = FakePlayer()
    m = YandexMusicModule(token="secret-token-123456", player=p)
    await m.setup()
    await m.start()
    assert m.health().state == ModuleState.RUNNING
    res = await m.handle_intent(Intent(IntentKind.MUSIC_SEARCH, "включи кино", query="кино"))
    assert res["ok"] and "кино" in res["text"]
    assert ("play", "кино") in p.calls
    assert (await m.handle_intent(Intent(IntentKind.LOCAL_MUSIC_COMMAND, "пауза", action="pause")))["text"] == "Поставила на паузу"
    assert (await m.handle_intent(Intent(IntentKind.LOCAL_MUSIC_COMMAND, "дальше", action="next")))["ok"]
    assert (await m.handle_intent(Intent(IntentKind.MUSIC_SEARCH, "включи радио маяк", query="маяк", action="radio")))["ok"]
    assert ("radio", "маяк") in p.calls
    assert "secret-token" not in m.health().detail


async def test_auth_error_degrades_and_masks():
    p = FakePlayer(fail=RuntimeError("401 unauthorized token expired"))
    m = YandexMusicModule(token="secret-token-123456", player=p)
    await m.setup()
    await m.start()
    res = await m.handle_intent(Intent(IntentKind.MUSIC_SEARCH, "включи кино", query="кино"))
    assert not res["ok"] and res["error"] == "auth"
    assert m.state == ModuleState.DEGRADED
    assert "secret-token" not in str(res)
    assert "secret-token" not in m.health().detail
    assert "переавториз" in m.health().detail


async def test_not_found_message():
    class P(FakePlayer):
        async def play(self, query=""):
            return {"ok": False, "error": "not_found", "message": "Ничего не найдено"}

    m = YandexMusicModule(token="t", player=P())
    await m.setup()
    await m.start()
    res = await m.handle_intent(Intent(IntentKind.MUSIC_SEARCH, "включи xyz", query="xyz"))
    assert not res["ok"] and "Ничего не найдено" in res["text"]
