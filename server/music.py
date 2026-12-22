import asyncio
import contextlib
import json
import logging
import time
import urllib.parse
import urllib.request
from typing import Awaitable, Callable

log = logging.getLogger("music")

PCM_CHUNK_BYTES = 19200  # 100ms @ 48000 Hz, 2ch, s16le
PCM_CHUNK_SECS = 0.10

RU_RADIO_STATIONS: list[tuple[str, str, tuple[str, ...]]] = [
    ("Европа Плюс", "https://ep256.hostingradio.ru:8052/europaplus256.mp3", ("европа плюс", "европа", "europa plus", "europa")),
    ("Ретро FM", "https://retroserver.streamr.ru:8043/retro256.mp3", ("ретро фм", "ретро fm", "ретро", "retro fm")),
    ("Наше Радио", "https://nashe1.hostingradio.ru/nashe-256", ("наше радио", "наше", "nashe")),
    ("DFM", "https://dfm.hostingradio.ru/dfm96.aacp", ("dfm", "дфм", "д фм")),
    ("Радио Рекорд", "https://radiorecord.hostingradio.ru/rr_main96.aacp", ("радио рекорд", "рекорд", "record")),
    ("Радио Джаз", "https://nashe1.hostingradio.ru/jazz-256", ("радио джаз", "джаз", "jazz")),
    ("Монте-Карло", "https://montecarlo.hostingradio.ru/montecarlo96.aacp", ("монте-карло", "монте карло", "monte carlo")),
    ("Русское Радио", "https://rusradio.hostingradio.ru/rusradio96.aacp", ("русское радио", "русское")),
    ("Радио Максимум", "https://maximum.hostingradio.ru/maximum96.aacp", ("радио максимум", "максимум", "maximum")),
    ("Бизнес FM", "https://bfm.hostingradio.ru:9075/fm", ("бизнес фм", "бизнес fm", "бизнес", "business fm")),
    ("Радио Маяк", "https://icecast-vgtrk.cdnvideo.ru/mayakfm_mp3_192kbps", ("радио маяк", "маяк", "mayak")),
    ("Вести FM", "https://icecast-vgtrk.cdnvideo.ru/vestifm_mp3_192kbps", ("вести фм", "вести fm", "вести", "vesti")),
    ("Серебряный Дождь", "https://silverrain.hostingradio.ru/silver128.mp3", ("серебряный дождь", "дождь", "silver rain")),
    ("Релакс FM", "https://pub0201.101.ru/stream/trust/mp3/128/24", ("релакс фм", "релакс fm", "релакс", "relax fm")),
    ("Авторадио", "http://23.105.238.4/gpm-avtoradio495.aacp", ("авторадио", "avtoradio")),
]


def resolve_ru_radio(query: str) -> tuple[int, str, str] | None:
    """Match a spoken Russian/English station query to a verified stream (idx, title, url)."""
    norm = " ".join((query or "").lower().replace("ё", "е").replace("-", " ").split())
    if not norm:
        idx, (title, url, _) = 0, RU_RADIO_STATIONS[0]
        return idx, title, url
    for idx, (title, url, aliases) in enumerate(RU_RADIO_STATIONS):
        for alias in aliases:
            a_norm = alias.replace("-", " ")
            if a_norm in norm or norm in a_norm:
                return idx, title, url
    return None


def _search_radio_browser(query: str) -> tuple[str, str] | None:
    """Fallback lookup on Radio Browser for lesser-known Russian stations."""
    q = (query or "").strip()
    if not q:
        return None
    url = (
        "https://de1.api.radio-browser.info/json/stations/search"
        f"?countrycode=RU&hidebroken=true&order=clickcount&reverse=true&limit=3&name={urllib.parse.quote(q)}"
    )
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "ai-speaker/1.0"})
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            items = json.loads(resp.read().decode("utf-8"))
        for item in items:
            stream = str(item.get("url_resolved") or item.get("url") or "").strip()
            name = str(item.get("name") or q).strip()
            if stream.startswith(("http://", "https://")):
                return name, stream
    except Exception:
        log.debug("[radio] Radio Browser fallback failed for %s", q, exc_info=True)
    return None


class YandexMusicPlayer:
    """Streams Yandex Music tracks via ffmpeg -> 48kHz stereo PCM with instant pause/next."""

    def __init__(self, token: str, on_pcm: Callable[[bytes], Awaitable[None]], on_clear: Callable[[], Awaitable[None]]):
        self._token = token.strip()
        self._on_pcm = on_pcm
        self._on_clear = on_clear
        self._client = None
        self._queue: list = []
        self._current_track = None
        self._wave_mode = False
        self._wave_batch_from: str | None = None
        self._playing = False
        self._radio_station: str | None = None
        self._radio_idx: int = -1
        self._paused = asyncio.Event()
        self._paused.set()  # set = not paused
        self._task: asyncio.Task | None = None
        self._ffmpeg_proc: asyncio.subprocess.Process | None = None

    @property
    def is_configured(self) -> bool:
        return bool(self._token)

    @property
    def is_playing(self) -> bool:
        return self._playing and self._paused.is_set()

    @property
    def radio_station(self) -> str | None:
        return self._radio_station if self._playing else None

    def _ensure_client(self):
        if self._client is None:
            from yandex_music import Client
            self._client = Client(self._token).init()
        return self._client

    def _fetch_wave_tracks(self) -> list:
        client = self._ensure_client()
        resp = client.rotor_station_tracks("user:onyourwave", queue=self._wave_batch_from)
        tracks = [st.track for st in resp.sequence if st.track]
        if tracks:
            self._wave_batch_from = str(tracks[-1].id)
        return tracks

    def _search_tracks(self, query: str) -> list:
        client = self._ensure_client()
        res = client.search(query, type_="track")
        if res and res.tracks and res.tracks.results:
            return list(res.tracks.results[:10])
        return []

    def _direct_url(self, track) -> str | None:
        infos = track.get_download_info(get_direct_links=True)
        mp3s = [i for i in infos if i.codec == "mp3" and i.direct_link]
        if not mp3s:
            mp3s = [i for i in infos if i.direct_link]
        if not mp3s:
            return None
        best = max(mp3s, key=lambda i: i.bitrate_in_kbps or 0)
        return best.direct_link

    async def play(self, query: str = "") -> dict:
        if not self.is_configured:
            return {
                "ok": False,
                "error": "yandex_music_token_missing",
                "message": "Токен Яндекс Музыки пока не задан в файле server/.env",
            }
        q = (query or "").strip()
        want_wave = (not q) or any(w in q.lower() for w in ("моя волна", "волну", "поток", "что-нибудь", "радио"))
        try:
            if want_wave:
                self._wave_mode = True
                self._wave_batch_from = None
                tracks = await asyncio.to_thread(self._fetch_wave_tracks)
                label = "Моя волна"
            else:
                self._wave_mode = False
                tracks = await asyncio.to_thread(self._search_tracks, q)
                label = f"поиск «{q}»"
        except Exception as e:
            log.exception("Yandex Music lookup failed")
            return {"ok": False, "error": str(e)}

        if not tracks:
            return {"ok": False, "error": "not_found", "message": f"Ничего не найдено по запросу: {q}"}

        await self.stop()
        self._radio_station = None
        self._radio_idx = -1
        self._queue = tracks
        self._playing = True
        self._paused.set()
        self._task = asyncio.create_task(self._play_loop())
        first = tracks[0]
        artists = ", ".join(a.name for a in (first.artists or []) if a.name)
        return {
            "ok": True,
            "mode": label,
            "track": f"{artists} — {first.title}" if artists else first.title,
        }

    async def play_radio(self, station: str = "") -> dict:
        resolved = resolve_ru_radio(station)
        if resolved is not None:
            idx, title, url = resolved
        else:
            idx = -1
            fb = await asyncio.to_thread(_search_radio_browser, station)
            if not fb:
                return {
                    "ok": False,
                    "error": "station_not_found",
                    "message": f"Не нашла радиостанцию: {station}",
                }
            title, url = fb

        await self.stop()
        self._radio_station = title
        self._radio_idx = idx
        self._playing = True
        self._paused.set()
        self._task = asyncio.create_task(self._radio_loop(url, title))
        return {"ok": True, "mode": "radio", "station": title}

    async def pause(self) -> dict:
        if not self._playing:
            return {"ok": False, "message": "Музыка сейчас не играет"}
        self._paused.clear()
        await self._on_clear()
        return {"ok": True, "state": "paused"}

    async def resume(self) -> dict:
        if not self._playing:
            return await self.play("")
        self._paused.set()
        return {"ok": True, "state": "playing"}

    async def next_track(self) -> dict:
        if self._playing and self._radio_station is not None:
            next_idx = (self._radio_idx + 1) % len(RU_RADIO_STATIONS)
            next_title = RU_RADIO_STATIONS[next_idx][0]
            return await self.play_radio(next_title)
        if not self._playing:
            return await self.play("")
        await self._kill_ffmpeg()
        await self._on_clear()
        self._paused.set()
        return {"ok": True, "state": "skipped"}

    async def like_current(self) -> dict:
        if not self.is_configured or not self._current_track:
            return {"ok": False, "message": "Сейчас нет активного трека для лайка"}
        try:
            client = self._ensure_client()
            await asyncio.to_thread(client.users_likes_tracks_add, self._current_track.id)
            return {"ok": True, "liked": self._current_track.title}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    async def stop(self) -> dict:
        self._playing = False
        self._radio_station = None
        self._radio_idx = -1
        self._paused.set()
        if self._task and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        await self._kill_ffmpeg()
        self._task = None
        self._queue.clear()
        self._current_track = None
        await self._on_clear()
        return {"ok": True, "state": "stopped"}

    async def _kill_ffmpeg(self) -> None:
        proc = self._ffmpeg_proc
        self._ffmpeg_proc = None
        if proc and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            try:
                await asyncio.wait_for(proc.wait(), timeout=0.15)
            except asyncio.TimeoutError:
                async def _reap(p):
                    with contextlib.suppress(Exception):
                        await p.wait()
                asyncio.create_task(_reap(proc))

    async def _play_loop(self) -> None:
        try:
            while self._playing:
                if not self._queue:
                    if self._wave_mode:
                        self._queue = await asyncio.to_thread(self._fetch_wave_tracks)
                    if not self._queue or not self._playing:
                        break
                track = self._queue.pop(0)
                self._current_track = track
                url = await asyncio.to_thread(self._direct_url, track)
                if not url or not self._playing:
                    continue
                log.info("Playing track: %s", track.title)
                await self._stream_url(url)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Music loop error")
        finally:
            self._playing = False
            self._current_track = None

    async def _radio_loop(self, url: str, title: str) -> None:
        try:
            while self._playing:
                log.info("[radio] streaming %s (%s)", title, url)
                await self._stream_url(url)
                if not self._playing:
                    break
                await asyncio.sleep(1.0)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Radio loop error")
        finally:
            self._playing = False
            self._radio_station = None
            self._radio_idx = -1

    async def _stream_url(self, url: str) -> None:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-reconnect",
            "1",
            "-reconnect_streamed",
            "1",
            "-i",
            url,
            "-f",
            "s16le",
            "-ac",
            "2",
            "-ar",
            "48000",
            "pipe:1",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        self._ffmpeg_proc = proc
        assert proc.stdout is not None
        prefill = 3
        next_tick = time.monotonic()
        try:
            while self._playing:
                await self._paused.wait()
                chunk = await proc.stdout.readexactly(PCM_CHUNK_BYTES)
                if prefill > 0:
                    prefill -= 1
                    next_tick = time.monotonic() + PCM_CHUNK_SECS
                else:
                    now = time.monotonic()
                    if now < next_tick:
                        await asyncio.sleep(next_tick - now)
                    elif now - next_tick > 0.3:
                        next_tick = now
                    next_tick += PCM_CHUNK_SECS
                await self._on_pcm(chunk)
        except asyncio.IncompleteReadError as e:
            if e.partial and self._playing:
                pad = e.partial + b"\x00" * ((-len(e.partial)) % 4)
                if pad:
                    await self._on_pcm(pad)
        finally:
            await self._kill_ffmpeg()
