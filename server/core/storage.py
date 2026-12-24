from __future__ import annotations

import sqlite3
import time
from pathlib import Path


class Journal:
    """SQLite-журнал метаданных (без промптов/текстов фраз)."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path))
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                kind TEXT NOT NULL,
                source TEXT,
                provider TEXT,
                model TEXT,
                latency_ms REAL,
                tokens INTEGER,
                external INTEGER NOT NULL DEFAULT 0,
                ok INTEGER NOT NULL DEFAULT 1,
                error TEXT
            )
            """
        )
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_requests_ts ON requests(ts)")
        self._conn.commit()

    def log(
        self,
        *,
        kind: str,
        source: str = "",
        provider: str = "",
        model: str = "",
        latency_ms: float = 0.0,
        tokens: int = 0,
        external: bool = False,
        ok: bool = True,
        error: str = "",
    ) -> None:
        self._conn.execute(
            "INSERT INTO requests(ts, kind, source, provider, model, latency_ms, tokens, external, ok, error)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (time.time(), kind, source, provider, model, latency_ms, tokens, int(external), int(ok), error),
        )
        self._conn.commit()

    def count(self) -> int:
        cur = self._conn.execute("SELECT COUNT(*) FROM requests")
        return int(cur.fetchone()[0])

    def prune(self, keep_days: float = 30.0) -> int:
        cur = self._conn.execute("DELETE FROM requests WHERE ts < ?", (time.time() - keep_days * 86400,))
        self._conn.commit()
        return cur.rowcount

    def close(self) -> None:
        self._conn.close()

    def backup(self, dest: str | Path) -> None:
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(str(dest)) as out:
            self._conn.backup(out)
