from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from server.core.types import Intent, IntentKind, ModuleHealth, ModuleState

log = logging.getLogger("yandex_music")

DEFAULT_VOLUME_STEP = 5


class YandexMusicModule:
    """Модуль Яндес Музыки: прямые команды/API мимо LLM, degradation без токена."""

    name = "yandex_music"

    def __init__(
        self,
        *,
        token: str = "",
        enabled: bool = True,
        on_pcm: Callable[[bytes], Awaitable[None]] | None = None,
        on_clear: Callable[[], Awaitable[None]] | None = None,
        player: Any | None = None,
        volume_step: int = DEFAULT_VOLUME_STEP,
    ):
        self._token = (token or "").strip()
        self._enabled = enabled
        self._on_pcm = on_pcm
        self._on_clear = on_clear
        self._player = player
        self._owns_player = player is None
        self._state = ModuleState.STOPPED
        self._detail = ""
        self.volume_step = volume_step

    @property
    def state(self) -> ModuleState:
        return self._state

    @property
    def configured(self) -> bool:
        return self._state in (ModuleState.RUNNING, ModuleState.DEGRADED)

    async def setup(self) -> None:
        if not self._enabled:
            self._state = ModuleState.DISABLED
            self._detail = "модуль музыки отключён конфигом"
            return
        if self._player is None:
            if not self._token:
                self._state = ModuleState.DISABLED
                self._detail = "токен Яндекс Музыки не задан — модуль выключен"
                return
            from server.music import YandexMusicPlayer

            async def _on_pcm(pcm: bytes) -> None:
                if self._on_pcm is not None:
                    await self._on_pcm(pcm)

            async def _on_clear() -> None:
                if self._on_clear is not None:
                    await self._on_clear()

            self._player = YandexMusicPlayer(self._token, on_pcm=_on_pcm, on_clear=_on_clear)

    async def start(self) -> None:
        if self._player is not None and self._state != ModuleState.DISABLED:
            self._state = ModuleState.RUNNING
            self._detail = "готов (токен задан)" if self._token or not self._owns_player else "готов"

    async def stop(self) -> None:
        if self._player is not None and hasattr(self._player, "stop"):
            try:
                await self._player.stop()
            except Exception as exc:
                log.warning("остановка музыки: %s", type(exc).__name__)
        self._state = ModuleState.DISABLED if not self._enabled else ModuleState.STOPPED

    def health(self) -> ModuleHealth:
        if self._state == ModuleState.DEGRADED:
            return ModuleHealth(self.name, self._state, self._detail or "degraded")
        return ModuleHealth(self.name, self._state, self._detail)

    def _degrade(self, error: str) -> None:
        self._state = ModuleState.DEGRADED
        self._detail = (
            f"ошибка авторизации/API Яндекс Музыки ({error}); переавторизуйтесь и обновите "
            "YANDEX_MUSIC_TOKEN"
        )

    async def handle_intent(self, intent: Intent) -> dict[str, Any]:
        """Выполнить музыкальную команду; вернуть {ok, text, action?, delta?}."""
        if intent.kind == IntentKind.LOCAL_MUSIC_COMMAND and intent.action in ("volume_up", "volume_down"):
            delta = self.volume_step if intent.action == "volume_up" else -self.volume_step
            return {"ok": True, "action": "volume", "delta": delta, "text": "Громкость изменена"}

        if self._state == ModuleState.DISABLED or self._player is None:
            return {
                "ok": False,
                "error": "music_disabled",
                "text": "Яндекс Музыка сейчас недоступна: не задан токен",
            }

        action = intent.action
        query = intent.query
        try:
            if intent.kind == IntentKind.MUSIC_SEARCH:
                if action == "radio" or (query and "радио" in query.lower() and hasattr(self._player, "play_radio")):
                    if action == "radio" and query:
                        res = await self._player.play_radio(query)
                    else:
                        res = await self._player.play(query)
                else:
                    res = await self._player.play(query)
            elif action == "pause":
                res = await self._player.pause()
            elif action == "resume":
                res = await self._player.resume()
            elif action == "next":
                res = await self._player.next_track()
            elif action == "prev":
                if hasattr(self._player, "previous_track"):
                    res = await self._player.previous_track()
                else:
                    res = await self._player.next_track()
            elif action == "stop":
                res = await self._player.stop()
            elif action == "like":
                if hasattr(self._player, "like_current"):
                    res = await self._player.like_current()
                else:
                    res = {"ok": False, "message": "Лайк не поддерживается"}
            elif action == "wave":
                res = await self._player.play("моя волна")
            else:
                res = {"ok": False, "error": "unknown_action", "message": "Не поняла музыкальную команду"}
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"
            log.warning("Yandex Music error: %s", msg)
            if any(w in msg.lower() for w in ("token", "unauthorized", "401", "auth", "login")):
                self._degrade(type(exc).__name__)
                return {"ok": False, "error": "auth", "text": "Нужно обновить токен Яндекс Музыки"}
            self._state = ModuleState.DEGRADED
            self._detail = f"ошибка: {type(exc).__name__}"
            return {"ok": False, "error": "music_error", "text": "Не удалось выполнить музыкальную команду"}

        ok = bool(res.get("ok", False))
        if not ok:
            err = str(res.get("error") or "")
            if any(w in err.lower() for w in ("token", "auth", "401")):
                self._degrade(err)
                return {"ok": False, "error": "auth", "text": "Нужно обновить токен Яндекс Музыки"}
            msg = res.get("message") or res.get("error") or "Не удалось выполнить команду"
            return {"ok": False, "error": "not_ok", "text": str(msg)}

        text = _success_text(intent, res)
        return {"ok": True, "text": text, "raw": res}


def _success_text(intent: Intent, res: dict[str, Any]) -> str:
    if intent.kind == IntentKind.MUSIC_SEARCH:
        track = res.get("track") or res.get("station")
        if track:
            return f"Включаю {track}"
        return "Включаю музыку"
    return {
        "pause": "Поставила на паузу",
        "resume": "Продолжаю",
        "next": "Включаю следующий трек",
        "prev": "Включаю предыдущий трек",
        "stop": "Выключила музыку",
        "like": "Добавила в любимые",
        "wave": "Включаю мою волну",
    }.get(intent.action, "Готово")
