from __future__ import annotations

import logging
import re
from typing import Iterable

_TOKEN_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]+", re.IGNORECASE)


class SecretMaskingFilter(logging.Filter):
    """Маскирует известные секреты и Bearer-токены в сообщениях логов."""

    def __init__(self, secrets: Iterable[str] = ()):
        super().__init__()
        self._secrets = [s for s in secrets if s and len(s) >= 6]

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        masked = _TOKEN_RE.sub(r"\1***", msg)
        for s in self._secrets:
            if s in masked:
                masked = masked.replace(s, "***")
        if masked != msg:
            record.msg = masked
            record.args = ()
        return True


def setup_logging(level: str = "INFO", secrets: Iterable[str] = ()) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    root = logging.getLogger()
    for h in root.handlers:
        h.addFilter(SecretMaskingFilter(secrets))
