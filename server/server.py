import asyncio
import json
import logging
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
import numpy as np
from aiohttp import WSMsgType, web

from aec import EchoCanceller
from chime import alarm_chime_pcm, confirm_chime_pcm, sleep_chime_pcm, wake_chime_pcm
from config import load_settings
from gemini_live import GeminiLiveSession
from music import YandexMusicPlayer
from session_logger import SessionLogger
from timers import TimerManager
from wakeword import WakeWordDetector, could_be_local_command_prefix, parse_local_command

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("server")

FRAME_MIC = 0x01
FRAME_VOICE = 0x02
FRAME_MUSIC = 0x03
FRAME_MIC_REF = 0x04


def _load_takt_bridge_cfg(env_path: Path | None) -> tuple[str, str]:
    """Read (base_url, secret) from avito_bridge.env without logging the secret."""
    if not env_path or not env_path.is_file():
        return "https://taktlab.ru", ""
    cfg: dict[str, str] = {}
    for raw in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        cfg[k.strip()] = v.strip().strip('"').strip("'")
    url = (cfg.get("AVITO_BRIDGE_URL") or "https://taktlab.ru").rstrip("/")
    secret = cfg.get("AVITO_BRIDGE_SECRET", "").strip()
    return url, secret


def _fetch_recent_takt_leads(url: str, secret: str, since: str) -> list[dict]:
    qs = urllib.parse.urlencode({"since": since}) if since else ""
    endpoint = f"{url}/api/leads/recent" + (f"?{qs}" if qs else "")
    req = urllib.request.Request(endpoint, headers={"X-Avito-Secret": secret}, method="GET")
    with urllib.request.urlopen(req, timeout=8.0) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if isinstance(data, dict) and data.get("ok") and isinstance(data.get("leads"), list):
        return data["leads"]
    return []


def should_escalate_local_window(
    *,
    elapsed_sec: float,
    base_window_sec: float,
    max_window_sec: float,
    since_last_speech_sec: float,
    text: str,
    is_final: bool,
    speech_grace_sec: float = 0.9,
) -> bool:
    """Decide whether to end the 0-cost local command window and escalate to Gemini."""
    if text and (is_final or not could_be_local_command_prefix(text)):
        return True
    if elapsed_sec >= max_window_sec:
        return True
    if elapsed_sec >= base_window_sec:
        has_local_prefix = bool(text and could_be_local_command_prefix(text))
        return (since_last_speech_sec >= speech_grace_sec) and not has_local_prefix
    return False


class SpeakerBridge:
    def __init__(self, settings):
        self.settings = settings
        self._ws: web.WebSocketResponse | None = None
        self._ws_lock = asyncio.Lock()
        self._dialog_lock = asyncio.Lock()
        self._active = False
        self._activating = False
        self._hw_muted = False
        self._dialog_started_at = 0.0
        self._wake_chime = wake_chime_pcm()
        self._sleep_chime = sleep_chime_pcm()
        self._confirm_chime = confirm_chime_pcm()
        self._alarm_chime = alarm_chime_pcm()
        self._local_listening = False
        self._local_started_at = 0.0
        self._local_last_speech_ts = 0.0
        self._local_wake_phrase = ""
        self._local_prebuf: list[bytes] = []
        self._local_lock = asyncio.Lock()
        self._local_cmds_count = 0

        self._takt_bridge_url, self._takt_bridge_secret = _load_takt_bridge_cfg(settings.takt_bridge_env)
        self._takt_poll_task: asyncio.Task | None = None
        self._takt_seen_ts: str = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        self.timers = TimerManager(on_fire=self._on_timer_fire, storage_path=settings.timers_file)

        self.session_log = SessionLogger(settings.session_log_dir, audio_dir=settings.audio_capture_dir)
        self.aec = EchoCanceller(
            stream_delay_ms=settings.aec_stream_delay_ms,
            use_dual_mic=settings.aec_dual_mic,
            output_gain=settings.aec_output_gain,
        )
        self.session_log.log_event(
            "server_start",
            model=settings.gemini_model,
            voice=settings.gemini_voice,
            wake_words=settings.wake_words,
            duck_level=settings.duck_level,
            idle_timeout_sec=settings.dialog_idle_timeout_sec,
            music_idle_timeout_sec=settings.music_idle_timeout_sec,
            aec_delay_ms=settings.aec_stream_delay_ms,
            aec_dual_mic=settings.aec_dual_mic,
        )

        self.wakeword: WakeWordDetector | None = None
        if settings.vosk_model_dir.is_dir():
            self.wakeword = WakeWordDetector(
                settings.vosk_model_dir,
                settings.wake_words,
                on_heard=self.session_log.log_wake,
            )
        else:
            log.warning("[wakeword] model dir not found: %s", settings.vosk_model_dir)

        self.music = YandexMusicPlayer(
            token=settings.yandex_music_token,
            on_pcm=self.send_music_pcm,
            on_clear=self.send_clear_music,
        )
        self.gemini = GeminiLiveSession(
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
            voice=settings.gemini_voice,
            duck_level=settings.duck_level,
            on_voice_pcm=self.send_voice_pcm,
            on_clear_voice=self.send_clear_voice,
            on_led=self.send_led,
            on_duck=self.send_duck,
            on_volume=self.send_volume,
            music_player=self.music,
            timer_manager=self.timers,
            idle_timeout_sec=settings.dialog_idle_timeout_sec,
            music_idle_timeout_sec=settings.music_idle_timeout_sec,
            resumption_ttl_sec=settings.resumption_ttl_sec,
            usd_rub_rate=settings.usd_rub_rate,
            on_dialog_end=self.deactivate_dialog,
            session_logger=self.session_log,
        )

    @property
    def is_active(self) -> bool:
        return self._active

    @property
    def speaker_connected(self) -> bool:
        return self._ws is not None and not self._ws.closed

    async def send_json(self, payload: dict) -> None:
        async with self._ws_lock:
            ws = self._ws
            if ws and not ws.closed:
                await ws.send_str(json.dumps(payload, ensure_ascii=False))

    async def _send_binary(self, tag: int, pcm: bytes) -> None:
        async with self._ws_lock:
            ws = self._ws
            if ws and not ws.closed:
                await ws.send_bytes(bytes([tag]) + pcm)

    async def send_voice_pcm(self, pcm: bytes) -> None:
        await self._send_binary(FRAME_VOICE, pcm)

    async def send_music_pcm(self, pcm: bytes) -> None:
        await self._send_binary(FRAME_MUSIC, pcm)

    async def send_clear_voice(self) -> None:
        await self.send_json({"type": "clear_voice"})

    async def send_clear_music(self) -> None:
        await self.send_json({"type": "clear_music"})

    async def send_led(self, state: str) -> None:
        self.session_log.log_led(state)
        await self.send_json({"type": "led", "state": state})

    async def send_duck(self, target: float) -> None:
        self.session_log.log_event("duck", target=target)
        await self.send_json({"type": "duck", "target": target})

    async def send_volume(self, percent: int | None = None, delta: int | None = None) -> None:
        self.session_log.log_event("volume", percent=percent, delta=delta)
        payload: dict[str, object] = {"type": "volume"}
        if percent is not None:
            payload["set"] = percent
        elif delta is not None:
            payload["delta"] = delta
        await self.send_json(payload)

    async def _ws_keepalive(self, ws: web.WebSocketResponse) -> None:
        interval = max(0.02, float(self.settings.ws_keepalive_sec))
        while self._ws is ws and not ws.closed:
            await asyncio.sleep(interval)
            if self._ws is ws and not ws.closed:
                try:
                    await self.send_json({"type": "ping"})
                except Exception:
                    return

    async def _start_local_listen(self, hit: str) -> None:
        async with self._local_lock:
            if self._active or self._local_listening:
                return
            self._local_listening = True
            self._local_started_at = time.monotonic() + 0.25
            self._local_last_speech_ts = 0.0
            self._local_wake_phrase = hit
            self._local_prebuf.clear()
        log.info("[local] wake='%s' -> listening for local cmd (%.1fs)", hit, self.settings.local_cmd_window_sec)
        if self.music.is_playing:
            await self.send_duck(self.settings.duck_level)
        await self.send_led("listening")
        if self.speaker_connected:
            await self.send_voice_pcm(self._wake_chime)
        if self.wakeword:
            self.wakeword.reset(cooldown_sec=0.15)

    async def _execute_local_command(self, cmd: dict, raw_text: str) -> None:
        async with self._local_lock:
            if not self._local_listening or self._active:
                return
            self._local_listening = False
            self._local_prebuf.clear()
        action = cmd.get("action")
        res: dict = {"ok": True}
        if action == "volume":
            await self.send_volume(percent=cmd.get("percent"), delta=cmd.get("delta"))
        elif action == "music":
            mcmd = cmd.get("cmd")
            if mcmd == "pause":
                res = await self.music.pause()
            elif mcmd == "resume":
                res = await self.music.resume()
            elif mcmd == "next":
                res = await self.music.next_track()
            elif mcmd == "stop":
                res = await self.music.stop()
            elif mcmd == "like":
                res = await self.music.like_current()
            elif mcmd == "play":
                res = await self.music.play(str(cmd.get("query") or ""))
        self._local_cmds_count += 1
        self.session_log.log_local_command(raw_text, cmd, res)
        log.info("[local] executed 0-cost cmd: %s -> %s", cmd, res)
        if self.speaker_connected:
            await self.send_voice_pcm(self._confirm_chime)
        if self.music.is_playing:
            await self.send_duck(1.0)
        await self.send_led("idle")
        if self.wakeword:
            self.wakeword.reset()

    async def _escalate_local_to_gemini(self) -> None:
        async with self._local_lock:
            if not self._local_listening:
                return
            self._local_listening = False
            prebuf = list(self._local_prebuf)
            self._local_prebuf.clear()
            phrase = self._local_wake_phrase or "окей гугл"
        if self._active or self._activating:
            return
        self._activating = True
        log.info("[local] escalating to Gemini (prebuf=%d chunks)", len(prebuf))
        await self.activate_dialog(reason=f"wakeword:{phrase}", play_chime=False, initial_pcm=prebuf)

    async def _on_timer_fire(self, entry: dict) -> None:
        self.session_log.log_event(
            "timer_fire",
            timer_id=entry.get("id"),
            kind=entry.get("kind"),
            label=entry.get("label"),
        )
        if self.music.is_playing:
            await self.send_duck(self.settings.duck_level)
        await self.send_led("takt_lead")
        if self.speaker_connected:
            await self.send_voice_pcm(self._alarm_chime)
        if not self._active:
            await self.activate_dialog(reason=f"timer:{entry.get('id')}", play_chime=False)
        await self.gemini.announce_timer_fire(entry)
        mq = str(entry.get("music_query") or "").strip()
        if mq:
            if "радио" in mq.lower():
                station = mq.lower().replace("радио", "").strip()
                res = await self.music.play_radio(station)
            else:
                res = await self.music.play(mq)
            self.session_log.log_music("alarm_music", res)

    def start_takt_poller(self) -> None:
        if not self._takt_bridge_secret or (self._takt_poll_task and not self._takt_poll_task.done()):
            return
        log.info("[takt-bridge] polling %s/api/leads/recent every %.1fs (since=%s)", self._takt_bridge_url, self.settings.takt_lead_poll_sec, self._takt_seen_ts)
        self._takt_poll_task = asyncio.create_task(self._takt_poll_loop())

    async def stop_takt_poller(self) -> None:
        if self._takt_poll_task and not self._takt_poll_task.done():
            self._takt_poll_task.cancel()
            try:
                await self._takt_poll_task
            except asyncio.CancelledError:
                pass
        self._takt_poll_task = None

    async def _takt_poll_loop(self) -> None:
        interval = max(1.0, float(self.settings.takt_lead_poll_sec))
        while True:
            await asyncio.sleep(interval)
            try:
                leads = await asyncio.to_thread(
                    _fetch_recent_takt_leads,
                    self._takt_bridge_url,
                    self._takt_bridge_secret,
                    self._takt_seen_ts,
                )
            except Exception as e:
                log.debug("[takt-bridge] poll error: %s", e)
                continue
            for lead in leads:
                ts = str(lead.get("ts") or "")
                if ts and ts > self._takt_seen_ts:
                    self._takt_seen_ts = ts
                self.session_log.log_event(
                    "takt_lead",
                    source=str(lead.get("source") or "taktlab.ru"),
                    task=str(lead.get("task") or ""),
                )
                if not self._active:
                    await self.activate_dialog(reason="takt_lead_site", play_chime=False)
                await self.gemini.announce_takt_lead(lead)

    async def activate_dialog(
        self,
        reason: str,
        play_chime: bool = True,
        initial_pcm: list[bytes] | None = None,
    ) -> None:
        try:
            async with self._dialog_lock:
                if self._active:
                    return
                self._active = True
                self._dialog_started_at = time.monotonic()
                self.session_log.start_dialog(reason)
                log.info("[dialog] ACTIVATED (%s)", reason)
                if self.music.is_playing:
                    await self.send_duck(self.settings.duck_level)
                await self.send_led("listening")
                if play_chime and self.speaker_connected:
                    await self.send_voice_pcm(self._wake_chime)
                if self.wakeword:
                    self.wakeword.reset()
                self.gemini.start(initial_pcm=initial_pcm)
        finally:
            self._activating = False

    async def deactivate_dialog(self, silent: bool = False, reason: str = "idle") -> None:
        async with self._dialog_lock:
            if not self._active:
                return
            self._active = False
            dur = max(0.0, time.monotonic() - self._dialog_started_at)
            log.info("[dialog] DEACTIVATED -> idle (reason=%s silent=%s %.1fs)", reason, silent, dur)
            await self.gemini.stop()
            usage_summary = self.gemini.get_dialog_usage()
            self.session_log.end_dialog(reason, silent, dur, usage_summary=usage_summary)
            if not silent and self.speaker_connected:
                await self.send_voice_pcm(self._sleep_chime)
            if self.music.is_playing:
                await self.send_duck(1.0)
            await self.send_led("idle")
            if self.wakeword:
                self.wakeword.reset()

    async def handle_ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(max_msg_size=1024 * 1024, heartbeat=10.0)
        await ws.prepare(request)

        old = self._ws
        self._ws = ws
        if old and not old.closed:
            await old.close()

        self.aec.reset()
        log.info("Speaker connected from %s (mode=idle, aec3=on delay=%dms)", request.remote, self.aec.stream_delay_ms)
        self.session_log.log_event("speaker_connect", remote=str(request.remote))
        keepalive_task = asyncio.create_task(self._ws_keepalive(ws))

        try:
            async for msg in ws:
                if msg.type == WSMsgType.BINARY and len(msg.data) > 1:
                    tag = msg.data[0]
                    pcm = msg.data[1:]
                    if tag == FRAME_MIC_REF:
                        gain_override = (
                            self.settings.aec_music_output_gain
                            if (self.music.is_playing and not self._active and not self._local_listening)
                            else None
                        )
                        clean_pcm, ref_pcm, _raw_rms, clean_rms = await asyncio.to_thread(
                            self.aec.process_3ch_40ms, pcm, gain_override
                        )
                        if not clean_pcm:
                            continue
                        self.session_log.write_ref_pcm(ref_pcm)
                        self.gemini.set_last_erle(self.aec.last_erle_db)
                    elif tag == FRAME_MIC:
                        clean_pcm = pcm
                        if len(pcm) >= 2:
                            clean_rms = float(np.sqrt(np.mean(np.frombuffer(pcm, dtype=np.int16).astype(np.float64) ** 2)))
                        else:
                            clean_rms = 0.0
                    else:
                        continue

                    if self._active:
                        self.gemini.push_mic_audio(clean_pcm)
                    elif self._local_listening and self.wakeword and not self._activating:
                        now = time.monotonic()
                        if clean_rms >= 220.0:
                            self._local_last_speech_ts = now
                        self._local_prebuf.append(clean_pcm)
                        if len(self._local_prebuf) > 140:
                            self._local_prebuf.pop(0)
                        text, is_final = await asyncio.to_thread(self.wakeword.feed_text, clean_pcm)
                        cmd = (
                            parse_local_command(
                                text,
                                is_final=is_final,
                                music_playing=self.music.is_playing,
                                music_active=self.music._playing,
                            )
                            if text
                            else None
                        )
                        if cmd:
                            asyncio.create_task(self._execute_local_command(cmd, text))
                        elif should_escalate_local_window(
                            elapsed_sec=now - self._local_started_at,
                            base_window_sec=self.settings.local_cmd_window_sec,
                            max_window_sec=self.settings.local_cmd_max_window_sec,
                            since_last_speech_sec=(now - self._local_last_speech_ts) if self._local_last_speech_ts > 0 else 999.0,
                            text=text,
                            is_final=is_final,
                        ):
                            asyncio.create_task(self._escalate_local_to_gemini())
                    elif self.wakeword and not self._activating:
                        hit = await asyncio.to_thread(
                            self.wakeword.feed, clean_pcm, music_playing=self.music.is_playing
                        )
                        if hit:
                            asyncio.create_task(self._start_local_listen(hit))
                elif msg.type == WSMsgType.TEXT:
                    await self._handle_ctrl(msg.data)
                elif msg.type == WSMsgType.ERROR:
                    log.warning("WS error: %s", ws.exception())
                    self.session_log.log_error("ws", str(ws.exception()))
        finally:
            keepalive_task.cancel()
            self._local_listening = False
            self._local_prebuf.clear()
            if self._ws is ws:
                self._ws = None
                await self.deactivate_dialog(reason="ws_disconnect")
            log.info("Speaker disconnected")
            self.session_log.log_event("speaker_disconnect")
        return ws

    async def _handle_ctrl(self, raw: str) -> None:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return
        t = data.get("type")
        if t == "hello":
            self._hw_muted = bool(data.get("muted", False))
            log.info("Speaker hello: device=%s muted=%s", data.get("device"), self._hw_muted)
            self.session_log.log_event("speaker_hello", device=data.get("device"), muted=self._hw_muted)
            if self._hw_muted:
                await self.send_led("muted")
            else:
                await self.send_led("listening" if self._active else "idle")
        elif t == "button":
            btn = data.get("button") or {}
            name = str(btn.get("name") or "")
            state = str(btn.get("state") or "")
            code = btn.get("code")
            log.info("[button] name=%s state=%s code=%s", name, state, code)
            self.session_log.log_button(name, state, code)
            if name == "mic_switch":
                self._hw_muted = state == "off"
                if self._hw_muted:
                    await self.send_led("muted")
                else:
                    await self.send_led("listening" if self._active else "idle")
                    if self.speaker_connected:
                        await self.send_voice_pcm(self._wake_chime)
            elif name == "playpause" and state == "down":
                if self._active and self.gemini.is_speaking_audio and not self.music.is_playing:
                    await self.gemini.interrupt_speaking(reason="button:playpause")
                elif self.music.is_playing:
                    res = await self.music.pause()
                    self.session_log.log_music("pause_button", res)
                else:
                    res = await self.music.resume()
                    self.session_log.log_music("resume_button", res)
            elif name == "action" and state == "down":
                if self._local_listening:
                    await self._escalate_local_to_gemini()
                elif not self._active:
                    await self.activate_dialog(reason="button:action")
                else:
                    await self.gemini.interrupt_speaking(reason="button:action")

    async def handle_health(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "mode": "active" if self._active else "idle",
                "mic_hw_muted": self._hw_muted,
                "speaker_connected": self.speaker_connected,
                "gemini_connected": self.gemini.is_connected,
                "gemini_model": self.settings.gemini_model,
                "has_resumption_handle": self.gemini.has_resumption_handle,
                "music_configured": self.music.is_configured,
                "music_playing": self.music.is_playing,
                "radio_station": self.music.radio_station,
                "active_timers": self.timers.list_timers()["timers"],
                "takt_site_bridge": bool(self._takt_bridge_secret),
                "wake_words": self.wakeword.phrases if self.wakeword else [],
                "aec_enabled": True,
                "aec_delay_ms": self.aec.stream_delay_ms,
                "aec_output_gain": self.aec.output_gain,
                "aec_music_output_gain": self.settings.aec_music_output_gain,
                "ws_keepalive_sec": self.settings.ws_keepalive_sec,
                "local_commands_handled": self._local_cmds_count,
                "session_usage": self.gemini.session_usage,
                "last_erle_db": self.aec.last_erle_db,
                "music_idle_timeout_sec": self.settings.music_idle_timeout_sec,
                "audio_capture_dir": str(self.session_log.session_audio_dir) if self.session_log.session_audio_dir else None,
                "session_log_jsonl": str(self.session_log.jsonl_path) if self.session_log.jsonl_path else None,
                "session_log_md": str(self.session_log.md_path) if self.session_log.md_path else None,
            }
        )

    async def handle_takt_lead(self, request: web.Request) -> web.Response:
        secret = self.settings.takt_webhook_secret
        if secret:
            hdr = request.headers.get("X-Takt-Secret", "")
            if hdr != secret:
                return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "invalid_json"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "expected_object"}, status=400)

        self.session_log.log_event(
            "takt_lead",
            source=str(body.get("source") or "taktlab.ru"),
            task=str(body.get("task") or ""),
        )
        if not self._active:
            await self.activate_dialog(reason="takt_lead", play_chime=False)
        await self.gemini.announce_takt_lead(body)
        return web.json_response({"ok": True, "queued": not self.gemini.is_connected})

    async def handle_test_music(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "invalid_json"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "expected_object"}, status=400)
        action = str(body.get("action") or "play").strip().lower()
        query = str(body.get("query") or "").strip()
        if action == "play":
            res = await self.music.play(query)
        elif action == "radio":
            res = await self.music.play_radio(query)
        elif action == "pause":
            res = await self.music.pause()
        elif action == "resume":
            res = await self.music.resume()
        elif action == "next":
            res = await self.music.next_track()
        elif action == "stop":
            res = await self.music.stop()
        else:
            return web.json_response({"ok": False, "error": f"unknown action: {action}"}, status=400)
        self.session_log.log_music(action, res)
        return web.json_response(res)


BRIDGE_KEY = web.AppKey("bridge", SpeakerBridge)


def create_app() -> web.Application:
    settings = load_settings()
    if not settings.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is not set")

    bridge = SpeakerBridge(settings)
    app = web.Application()
    app[BRIDGE_KEY] = bridge
    app.router.add_get("/ws", bridge.handle_ws)
    app.router.add_get("/health", bridge.handle_health)
    app.router.add_post("/webhook/takt-lead", bridge.handle_takt_lead)
    app.router.add_post("/test/music", bridge.handle_test_music)

    async def on_startup(app_: web.Application) -> None:
        bridge.timers.start()
        bridge.start_takt_poller()

    async def on_shutdown(app_: web.Application) -> None:
        await bridge.stop_takt_poller()
        await bridge.timers.stop()
        await bridge.music.stop()
        await bridge.gemini.stop()
        bridge.session_log.close()

    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)
    return app


if __name__ == "__main__":
    cfg = load_settings()
    web.run_app(create_app(), host=cfg.host, port=cfg.port, access_log=None)
