from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class IntentKind(str, Enum):
    LOCAL_MUSIC_COMMAND = "local_music_command"
    MUSIC_SEARCH = "music_search"
    HOME_ASSISTANT = "home_assistant"
    GENERAL_QUERY = "general_query"
    UNKNOWN = "unknown"


@dataclass
class Intent:
    kind: IntentKind
    text: str
    query: str = ""
    confidence: float = 0.0
    reason: str = ""
    external: bool = False  # True если запрос уходит во внешний LLM
    action: str = ""
    value: Any = None
    params: dict[str, Any] = field(default_factory=dict)


class ModuleState(str, Enum):
    RUNNING = "running"
    DEGRADED = "degraded"
    DISABLED = "disabled"
    STOPPED = "stopped"
    ERROR = "error"


@dataclass
class ModuleHealth:
    name: str
    state: ModuleState
    detail: str = ""

    def as_dict(self) -> dict[str, str]:
        return {"name": self.name, "state": self.state.value, "detail": self.detail}
