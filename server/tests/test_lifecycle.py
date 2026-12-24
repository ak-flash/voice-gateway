import pytest

from server.core.registry import ModuleRegistry
from server.core.types import ModuleHealth, ModuleState


class Mod:
    def __init__(self, name, fail_start=False):
        self.name = name
        self.fail_start = fail_start
        self.calls = []

    async def setup(self):
        self.calls.append("setup")

    async def start(self):
        self.calls.append("start")
        if self.fail_start:
            raise RuntimeError("boom")

    async def stop(self):
        self.calls.append("stop")

    def health(self):
        if self.fail_start:
            return ModuleHealth(self.name, ModuleState.ERROR, "boom")
        return ModuleHealth(self.name, ModuleState.RUNNING, "ok")


async def test_error_isolated_and_registry_continues():
    reg = ModuleRegistry()
    good = Mod("good")
    bad = Mod("bad", fail_start=True)
    reg.register(good)
    reg.register(bad)
    await reg.start_all()
    assert good.calls == ["setup", "start"]
    assert bad.calls == ["setup", "start"]
    h = reg.health()
    assert h["good"]["state"] == "running"
    assert h["bad"]["state"] == "error"
    assert reg.any_error() is True
    await reg.stop_all()
    assert "stop" in good.calls and "stop" in bad.calls


def test_duplicate_register_rejected():
    reg = ModuleRegistry()
    reg.register(Mod("a"))
    with pytest.raises(ValueError):
        reg.register(Mod("a"))
