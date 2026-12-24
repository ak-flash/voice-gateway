from __future__ import annotations

"""Мониторинг компонентов и алерты (лог + опциональный webhook)."""

import asyncio
import inspect
import logging
import time
from typing import Any, Awaitable, Callable

import aiohttp

log = logging.getLogger("monitor")

_PROBLEM = {"down", "degraded"}


class AlertMonitor:
    """Периодически опрашивает состояния компонентов и шлёт алерт при переходе.

    Состояния: ok / degraded / down / disabled / unknown.
    Переход в down/degraded или восстановление из них → log + webhook (если задан).
    """

    def __init__(
        self,
        check: Callable[[], Any],
        *,
        interval_s: float = 30.0,
        webhook_url: str = "",
        webhook_timeout_s: float = 3.0,
    ):
        self.check = check
        self.interval_s = float(interval_s)
        self.webhook_url = webhook_url
        self.webhook_timeout_s = float(webhook_timeout_s)
        self.states: dict[str, str] = {}
        self.details: dict[str, str] = {}
        self.events: list[dict[str, Any]] = []
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    def snapshot(self) -> dict[str, Any]:
        return {
            "components": {k: {"state": self.states.get(k, "unknown"), "detail": self.details.get(k, "")}
                           for k in sorted(self.states)},
            "last_events": self.events[-10:],
        }

    async def start(self) -> None:
        if self.interval_s <= 0 or self._task is not None:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.check_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # монитор не должен ронять gateway
                log.warning("monitor check error: %s", type(exc).__name__)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_s)
            except asyncio.TimeoutError:
                pass

    async def check_once(self) -> dict[str, tuple[str, str]]:
        raw = self.check()
        if inspect.isawaitable(raw):
            raw = await raw
        current: dict[str, tuple[str, str]] = {}
        for comp, val in (raw or {}).items():
            if isinstance(val, tuple):
                state, detail = str(val[0]), str(val[1] if len(val) > 1 else "")
            else:
                state, detail = str(val), ""
            current[comp] = (state, detail)
            prev = self.states.get(comp)
            self.states[comp] = state
            self.details[comp] = detail
            if prev == state:
                continue
            if state in _PROBLEM:
                await self._emit("alert", comp, state, detail)
            elif prev in _PROBLEM and state not in _PROBLEM:
                await self._emit("recovered", comp, state, detail)
        return current

    async def _emit(self, event: str, component: str, state: str, detail: str) -> None:
        item = {
            "event": event,
            "component": component,
            "state": state,
            "detail": detail,
            "ts": int(time.time()),
        }
        self.events.append(item)
        if len(self.events) > 100:
            self.events = self.events[-100:]
        if event == "alert":
            log.warning("ALERT component=%s state=%s detail=%s", component, state, detail)
        else:
            log.info("RECOVERED component=%s state=%s detail=%s", component, state, detail)
        if not self.webhook_url:
            return
        try:
            timeout = aiohttp.ClientTimeout(total=self.webhook_timeout_s)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(self.webhook_url, json=item, allow_redirects=False) as resp:
                    if resp.status >= 400:
                        log.warning("alert webhook HTTP %s", resp.status)
        except Exception as exc:
            log.warning("alert webhook error: %s", type(exc).__name__)
