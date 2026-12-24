from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass, asdict
from typing import Any

import aiohttp

log = logging.getLogger("text-sink")


@dataclass
class TextDelivery:
    id: str
    text: str
    source: str
    delivered: list[str]
    ts_ms: int

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class TextSink:
    """Текстовая доставка ответа: /last (opt-in), лог без фразы, HA notify (опционально)."""

    def __init__(
        self,
        *,
        last_enabled: bool = False,
        ha_notify_enabled: bool = False,
        ha_url: str = "",
        ha_token: str = "",
        max_items: int = 20,
    ):
        self.last_enabled = last_enabled
        self.ha_notify_enabled = ha_notify_enabled
        self.ha_url = ha_url.rstrip("/")
        self.ha_token = ha_token
        self._history: deque[TextDelivery] = deque(maxlen=max_items)
        self.delivery_count = 0

    def deliver(self, text: str, *, source: str = "assistant", delivery_id: str = "") -> TextDelivery:
        delivered: list[str] = []
        # Лог: без текста фразы; только длина и источник.
        log.info("[answer] source=%s len=%d id=%s", source, len(text), delivery_id)
        delivered.append("log")
        if self.last_enabled:
            item = TextDelivery(
                id=delivery_id or f"t{int(time.time() * 1000)}",
                text=text,
                source=source,
                delivered=delivered,
                ts_ms=int(time.time() * 1000),
            )
            self._history.append(item)
            delivered.append("last")
        else:
            item = TextDelivery(
                id=delivery_id or "",
                text="",
                source=source,
                delivered=delivered,
                ts_ms=int(time.time() * 1000),
            )
        self.delivery_count += 1
        if self.last_enabled:
            self._history[-1].delivered.append("delivered-ok")
        return item

    async def deliver_ha_notify(self, text: str) -> bool:
        if not self.ha_notify_enabled or not self.ha_url or not self.ha_token:
            return False
        url = f"{self.ha_url}/api/services/notify/notify"
        headers = {"Authorization": f"Bearer {self.ha_token}", "Content-Type": "application/json"}
        try:
            timeout = aiohttp.ClientTimeout(total=5)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(url, json={"message": text}, headers=headers) as resp:
                    ok = resp.status < 300
                    if ok:
                        log.info("[answer] доставлено через HA notify len=%d", len(text))
                    return ok
        except Exception as exc:
            log.warning("[answer] HA notify error: %s", type(exc).__name__)
            return False

    def last(self) -> dict[str, Any] | None:
        if not self.last_enabled or not self._history:
            return None
        return self._history[-1].as_dict()
