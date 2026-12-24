from __future__ import annotations

import asyncio
import logging
import time
from typing import Protocol

from .types import ModuleHealth, ModuleState

log = logging.getLogger("modules")


class ManagedModule(Protocol):
    name: str

    async def setup(self) -> None: ...
    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    def health(self) -> ModuleHealth: ...


class ModuleRegistry:
    """Реестр модулей с lifecycle, health и изоляцией ошибок."""

    def __init__(self, default_timeout_s: float = 10.0):
        self._modules: dict[str, ManagedModule] = {}
        self._state: dict[str, ModuleHealth] = {}
        self._default_timeout = default_timeout_s

    def register(self, module: ManagedModule) -> None:
        name = getattr(module, "name", module.__class__.__name__)
        if name in self._modules:
            raise ValueError(f"модуль {name} уже зарегистрирован")
        self._modules[name] = module
        self._state[name] = ModuleHealth(name, ModuleState.STOPPED)

    def get(self, name: str) -> ManagedModule | None:
        return self._modules.get(name)

    async def start_all(self) -> None:
        for name, mod in self._modules.items():
            t0 = time.perf_counter()
            try:
                await asyncio.wait_for(mod.setup(), timeout=self._default_timeout)
                await asyncio.wait_for(mod.start(), timeout=self._default_timeout)
                hs = mod.health()
                self._state[name] = hs
                log.info("[module] %s запущен (%s, %.2fs)", name, hs.state.value, time.perf_counter() - t0)
            except Exception as exc:  # изоляция: один модуль не роняет gateway
                self._state[name] = ModuleHealth(name, ModuleState.ERROR, f"{type(exc).__name__}: {exc}")
                log.error("[module] %s не запустился: %s (продолжаем)", name, exc)

    async def stop_all(self) -> None:
        for name, mod in reversed(list(self._modules.items())):
            try:
                await asyncio.wait_for(mod.stop(), timeout=self._default_timeout)
            except Exception as exc:
                log.warning("[module] %s stop error: %s", name, exc)
            self._state[name] = ModuleHealth(name, ModuleState.STOPPED)

    def health(self) -> dict[str, dict[str, str]]:
        out: dict[str, dict[str, str]] = {}
        for name, mod in self._modules.items():
            try:
                hs = mod.health()
            except Exception as exc:
                hs = ModuleHealth(name, ModuleState.ERROR, f"{type(exc).__name__}: {exc}")
            out[name] = hs.as_dict()
        return out

    def any_error(self) -> bool:
        return any(h["state"] == ModuleState.ERROR.value for h in self.health().values())
