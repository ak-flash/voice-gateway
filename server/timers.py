import asyncio
import contextlib
import json
import logging
import secrets
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Awaitable, Callable

log = logging.getLogger("timers")


class TimerManager:
    """Persistent local asyncio timer and alarm manager (0 cloud cost while waiting)."""

    def __init__(
        self,
        on_fire: Callable[[dict], Awaitable[None]],
        storage_path: Path | None = None,
    ):
        self._on_fire = on_fire
        self._storage_path = Path(storage_path) if storage_path else None
        self._entries: list[dict] = []
        self._task: asyncio.Task | None = None
        self._load()

    def _load(self) -> None:
        if not self._storage_path or not self._storage_path.is_file():
            return
        try:
            raw = json.loads(self._storage_path.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                return
            now = time.time()
            self._entries = [e for e in raw if isinstance(e, dict) and float(e.get("fire_ts", 0)) > now]
            self._entries.sort(key=lambda e: float(e["fire_ts"]))
        except Exception:
            log.exception("[timers] failed to load %s", self._storage_path)

    def _save(self) -> None:
        if not self._storage_path:
            return
        try:
            self._storage_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._storage_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._entries, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._storage_path)
        except Exception:
            log.exception("[timers] failed to save %s", self._storage_path)

    def set_timer(self, seconds: int, label: str = "") -> dict:
        try:
            sec = int(seconds)
        except (TypeError, ValueError):
            return {"ok": False, "error": "invalid_seconds"}
        if sec < 1 or sec > 86400:
            return {"ok": False, "error": "seconds_out_of_range", "message": "Таймер от 1 секунды до 24 часов."}

        fire_ts = time.time() + sec
        fire_dt = datetime.fromtimestamp(fire_ts)
        entry = {
            "id": secrets.token_hex(3),
            "kind": "timer",
            "label": (label or "").strip() or "Таймер",
            "seconds": sec,
            "fire_ts": round(fire_ts, 3),
            "fire_at_local": fire_dt.strftime("%H:%M:%S"),
        }
        self._entries.append(entry)
        self._entries.sort(key=lambda e: float(e["fire_ts"]))
        self._save()
        log.info("[timers] set timer id=%s sec=%d label=%s", entry["id"], sec, entry["label"])
        return {"ok": True, **entry}

    def set_alarm(self, hour: int, minute: int, label: str = "", music_query: str = "") -> dict:
        try:
            h = int(hour)
            m = int(minute)
        except (TypeError, ValueError):
            return {"ok": False, "error": "invalid_time"}
        if not (0 <= h <= 23 and 0 <= m <= 59):
            return {"ok": False, "error": "time_out_of_range", "message": "Укажите час 0..23 и минуты 0..59."}

        now_dt = datetime.now()
        target = now_dt.replace(hour=h, minute=m, second=0, microsecond=0)
        if target <= now_dt:
            target += timedelta(days=1)

        mq = (music_query or "").strip()
        entry = {
            "id": secrets.token_hex(3),
            "kind": "alarm",
            "label": (label or "").strip() or f"Будильник на {h:02d}:{m:02d}",
            "hour": h,
            "minute": m,
            "music_query": mq,
            "fire_ts": round(target.timestamp(), 3),
            "fire_at_local": target.strftime("%Y-%m-%d %H:%M"),
        }
        before_len = len(self._entries)
        self._entries = [
            e
            for e in self._entries
            if not (e.get("kind") == "alarm" and e.get("hour") == h and e.get("minute") == m)
        ]
        replaced = len(self._entries) < before_len
        self._entries.append(entry)
        self._entries.sort(key=lambda e: float(e["fire_ts"]))
        self._save()
        log.info(
            "[timers] set alarm id=%s at=%s label=%s music=%s replaced=%s",
            entry["id"],
            entry["fire_at_local"],
            entry["label"],
            mq,
            replaced,
        )
        return {"ok": True, "replaced": replaced, **entry}

    def list_timers(self) -> dict:
        now = time.time()
        items = []
        for e in self._entries:
            rem = max(0, int(round(float(e["fire_ts"]) - now)))
            items.append(
                {
                    "id": e["id"],
                    "kind": e["kind"],
                    "label": e["label"],
                    "fire_at_local": e["fire_at_local"],
                    "remaining_sec": rem,
                }
            )
        return {"ok": True, "count": len(items), "timers": items}

    def cancel_timers(self, label: str = "") -> dict:
        q = (label or "").strip().lower()
        before = len(self._entries)
        if q in ("", "all", "все", "всё"):
            self._entries.clear()
        elif q in ("таймер", "таймеры", "timer"):
            self._entries = [e for e in self._entries if e.get("kind") != "timer"]
        elif q in ("будильник", "будильники", "alarm"):
            self._entries = [e for e in self._entries if e.get("kind") != "alarm"]
        else:
            self._entries = [
                e
                for e in self._entries
                if q not in str(e.get("label", "")).lower() and q not in str(e.get("kind", "")).lower()
            ]
        cancelled = before - len(self._entries)
        if cancelled > 0:
            self._save()
        return {"ok": True, "cancelled": cancelled, "remaining": len(self._entries)}

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._task = asyncio.create_task(self._tick_loop())

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        self._task = None

    async def _tick_loop(self) -> None:
        while True:
            await asyncio.sleep(0.4)
            now = time.time()
            due: list[dict] = []
            while self._entries and float(self._entries[0]["fire_ts"]) <= now:
                due.append(self._entries.pop(0))
            if due:
                self._save()
                for entry in due:
                    log.info("[timers] FIRED %s id=%s label=%s", entry.get("kind"), entry.get("id"), entry.get("label"))
                    asyncio.create_task(self._safe_fire(entry))

    async def _safe_fire(self, entry: dict) -> None:
        try:
            await self._on_fire(entry)
        except Exception:
            log.exception("[timers] on_fire callback failed")
