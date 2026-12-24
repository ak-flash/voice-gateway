from __future__ import annotations

import asyncio
import json
import logging
import signal
import time
from typing import Any

from aiohttp import WSMsgType, web

from server.adapters.ipc_host import GigaEdgeIpcHost
from server.adapters.mock_host import MockGigaEdgeHost
from server.adapters.text_sink import TextSink
from server.core.config import Config, load_config, mask_secret
from server.core.logging import setup_logging
from server.core.registry import ModuleRegistry
from server.core.storage import Journal
from server.core.types import Intent, IntentKind, ModuleState
from server.modules.intent import RuleBasedRouter, normalize_text
from server.modules.yandex_music import YandexMusicModule
from server.pipeline.aec import AudioEnhancer
from server.pipeline.frames import (
    FRAME_MIC,
    FRAME_MIC_REF,
    FRAME_MUSIC,
    FRAME_VOICE,
    MAX_FRAME_BYTES,
    FrameError,
    parse_ws_binary,
    validate_mic_payload,
)
from server.pipeline.rebuffer import Rebuffer
from server.providers.llm import LlmError, LlmNotConfigured, OpenAiCompatibleProvider
from server.providers.tts import TtsPipeline

log = logging.getLogger("gateway")


class Metrics:
    def __init__(self) -> None:
        self.counters: dict[str, float] = {
            "ws_connections_total": 0,
            "ws_lease_rejections_total": 0,
            "ws_auth_failures_total": 0,
            "ws_frames_in_total": 0,
            "ws_bytes_in_total": 0,
            "ws_frames_invalid_total": 0,
            "ws_disconnects_total": 0,
            "ws_reconnects_total": 0,
            "audio_ticks_sent_total": 0,
            "queries_total": 0,
            "ha_requests_total": 0,
            "music_commands_total": 0,
            "llm_requests_total": 0,
            "llm_errors_total": 0,
            "tts_requests_total": 0,
            "tts_errors_total": 0,
            "voice_played_total": 0,
            "voice_played_timer_total": 0,
            "text_fallbacks_total": 0,
        }
        self.started_at = time.time()

    def inc(self, name: str, n: float = 1) -> None:
        self.counters[name] = self.counters.get(name, 0) + n

    def render_prometheus(self, extra: dict[str, int] | None = None) -> str:
        lines = [f"# HELP voice_gateway_uptime_seconds Uptime", "# TYPE voice_gateway_uptime_seconds gauge"]
        lines.append(f"voice_gateway_uptime_seconds {time.time() - self.started_at:.1f}")
        for k, v in sorted(self.counters.items()):
            lines.append(f"voice_gateway_{k} {v:g}")
        for k, v in sorted((extra or {}).items()):
            name = k if k.startswith("rebuffer_") else f"rebuffer_{k}"
            lines.append(f"voice_gateway_{name} {v}")
        return "\n".join(lines) + "\n"


class Gateway:
    def __init__(self, config: Config, *, music_player: Any = None, host: Any = None, llm: Any = None):
        self.config = config
        self.metrics = Metrics()
        self.session_id = "s1"
        self._device = ""
        self._had_connection = False

        self.rebuffer = Rebuffer(
            sample_rate=config.audio.input_rate,
            tick_samples=config.audio.tick_samples,
            max_buffer_ms=config.audio.max_buffer_ms,
        )
        self.enhancer = AudioEnhancer(enabled=config.audio.aec_enabled)
        self.router = RuleBasedRouter()
        self.text_sink = TextSink(
            last_enabled=config.text.last_enabled,
            ha_notify_enabled=config.text.ha_notify_enabled,
            ha_url=config.text.ha_url,
            ha_token=config.text.ha_token,
        )
        self.journal = Journal(f"{config.storage.data_dir}/gateway.sqlite")
        self.registry = ModuleRegistry()
        self.music = YandexMusicModule(
            token=config.music.token,
            enabled=config.music.enabled,
            on_pcm=self.send_music_pcm,
            on_clear=self.send_clear_music,
            player=music_player,
        )
        self.registry.register(self.music)

        self.llm_enabled = bool(config.llm.enabled and config.llm.api_key)
        if llm is not None:
            self.llm = llm
        else:
            self.llm = OpenAiCompatibleProvider(
                base_url=config.llm.base_url,
                api_key=config.llm.api_key,
                model=config.llm.model,
                timeout_s=config.llm.timeout_s,
                proxy=config.llm.proxy,
            )

        if host is not None:
            self.host = host
        elif config.host.mode == "mock":
            self.host = MockGigaEdgeHost()
        elif config.host.mode == "vosk":
            from server.adapters.vosk_host import VoskHost

            self.host = VoskHost(
                config.host.vosk_model_dir,
                wake_words=config.host.vosk_wake_words,
            )
        else:
            self.host = GigaEdgeIpcHost(config.host.socket)
        self._wire_host_callbacks()

        self.tts = TtsPipeline(
            on_voice_pcm=self.send_voice_pcm,
            on_clear_voice=self.send_clear_voice,
        )
        self._ws: web.WebSocketResponse | None = None
        self._ws_leased = False
        self._ws_lock = asyncio.Lock()
        self._pending_ha: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._pending_text: dict[str, str] = {}
        self._req_counter = 0
        self._tick_seq = 0
        self._audio_started = False
        self._voice_timer: asyncio.Task[None] | None = None
        self._voice_epoch = 0
        self._voice_played_for_epoch = False
        self._background: set[asyncio.Task[Any]] = set()
        self._started = False

    # ---------- wiring ----------
    def _wire_host_callbacks(self) -> None:
        h = self.host
        h.on_query_text = self._on_query_text
        h.on_session_event = self._on_session_event
        h.on_assistant_result = self._on_assistant_result
        h.on_tts_start = self._on_tts_start
        h.on_tts_chunk = self._on_tts_chunk
        h.on_tts_end = self._on_tts_end
        h.on_error = self._on_host_error

    async def start(self) -> None:
        self.config.validate()
        await self.registry.start_all()
        await self.host.start()
        self._started = True
        log.info(
            "voice-gateway запущен: ws=%s:%d health=%s:%d host=%s music=%s llm=%s",
            self.config.ws.host,
            self.config.ws.port,
            self.config.health.host,
            self.config.health.port,
            self.config.host.mode,
            self.music.state.value,
            "on" if self.llm_enabled else "off",
        )

    async def stop(self) -> None:
        self._started = False
        if self._voice_timer:
            self._voice_timer.cancel()
            self._voice_timer = None
        for t in list(self._background):
            t.cancel()
        await self.registry.stop_all()
        try:
            await self.host.stop()
        except Exception as exc:
            log.warning("host stop error: %s", exc)
        if self._ws is not None and not self._ws.closed:
            await self._ws.close()
        self.journal.close()

    def ready(self) -> bool:
        host_ok = bool(getattr(self.host, "connected", False))
        return self._started and host_ok

    def health_payload(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "ready": self.ready(),
            "host": {"mode": self.config.host.mode, "connected": bool(getattr(self.host, "connected", False))},
            "modules": self.registry.health(),
        }

    # ---------- WS outbound ----------
    async def send_ws_json(self, msg: dict[str, Any]) -> bool:
        ws = self._ws
        if ws is None or ws.closed:
            return False
        try:
            await ws.send_json(msg)
            return True
        except Exception:
            return False

    async def send_ws_binary(self, tag: int, payload: bytes) -> bool:
        ws = self._ws
        if ws is None or ws.closed:
            return False
        try:
            await ws.send_bytes(bytes([tag]) + payload)
            return True
        except Exception:
            return False

    async def send_voice_pcm(self, pcm: bytes) -> None:
        await self.send_ws_binary(FRAME_VOICE, pcm)

    async def send_clear_voice(self) -> None:
        await self.send_ws_json({"type": "clear_voice"})

    async def send_music_pcm(self, pcm: bytes) -> None:
        await self.send_ws_binary(FRAME_MUSIC, pcm)

    async def send_clear_music(self) -> None:
        await self.send_ws_json({"type": "clear_music"})

    # ---------- WS inbound ----------
    def _auth_ok(self, request: web.Request) -> bool:
        token = request.query.get("token", "")
        if not token:
            auth = request.headers.get("Authorization", "")
            if auth.lower().startswith("bearer "):
                token = auth[7:].strip()
        if self.config.ws.allow_insecure and not self.config.ws.token:
            return True
        return bool(token) and token == self.config.ws.token

    async def handle_ws(self, request: web.Request) -> web.StreamResponse:
        if not self._auth_ok(request):
            self.metrics.inc("ws_auth_failures_total")
            return web.json_response({"error": "unauthorized"}, status=401)
        async with self._ws_lock:
            if self._ws_leased:
                self.metrics.inc("ws_lease_rejections_total")
                return web.json_response({"error": "client_already_connected"}, status=409)
            self._ws_leased = True
        ws = web.WebSocketResponse(max_msg_size=MAX_FRAME_BYTES, heartbeat=30.0)
        try:
            await ws.prepare(request)
        except Exception:
            async with self._ws_lock:
                self._ws_leased = False
            raise
        self._ws = ws
        if self._had_connection:
            self.metrics.inc("ws_reconnects_total")
        self.metrics.inc("ws_connections_total")
        self._had_connection = True
        self._audio_started = False

        hello_ack = {
            "type": "hello_ack",
            "protocol": 1,
            "session_id": self.session_id,
            "frame_ms": 50,
            "max_frame_bytes": MAX_FRAME_BYTES,
        }
        await ws.send_json(hello_ack)
        log.info("WS клиент подключён (device=%s)", self._device or "unknown")

        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    await self._handle_ws_text(msg.data)
                elif msg.type == WSMsgType.BINARY:
                    await self._handle_ws_binary(msg.data)
                elif msg.type == WSMsgType.ERROR:
                    log.warning("WS error: %s", ws.exception())
        except Exception as exc:
            log.warning("WS loop error: %s", type(exc).__name__)
        finally:
            async with self._ws_lock:
                self._ws_leased = False
            self._ws = None
            self.metrics.inc("ws_disconnects_total")
            log.info("WS клиент отключён")
        return ws

    async def _handle_ws_text(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            await self.send_ws_json({"type": "error", "code": "bad_json", "message": "ожидался JSON"})
            return
        t = msg.get("type")
        if t == "hello":
            if msg.get("protocol") != 1:
                await self.send_ws_json({"type": "error", "code": "unsupported_protocol", "message": "нужен protocol=1"})
                return
            self._device = str(msg.get("device", ""))
            await self.send_ws_json(
                {
                    "type": "hello_ack",
                    "protocol": 1,
                    "session_id": self.session_id,
                    "frame_ms": 50,
                    "max_frame_bytes": MAX_FRAME_BYTES,
                }
            )
        elif t == "heartbeat":
            await self.send_ws_json({"type": "heartbeat", "server_ts_ms": int(time.time() * 1000)})
        elif t == "voice_played":
            await self._on_voice_played(bool(msg.get("timer", False)))
        elif t == "text":
            text = str(msg.get("text", "")).strip()
            if text:
                task = asyncio.create_task(self.handle_text(text, source="text"))
                self._background.add(task)
                task.add_done_callback(self._background.discard)
        elif t == "button":
            log.debug("button event: %s", msg.get("button"))
        elif t == "muted":
            log.info("mic muted=%s", msg.get("muted"))
        else:
            await self.send_ws_json({"type": "error", "code": "unknown_type", "message": f"неизвестный тип {t}"})

    async def _handle_ws_binary(self, data: bytes) -> None:
        self.metrics.inc("ws_frames_in_total")
        self.metrics.inc("ws_bytes_in_total", len(data))
        try:
            frame = parse_ws_binary(data)
            if frame.tag in (FRAME_MIC, FRAME_MIC_REF):
                validate_mic_payload(frame.tag, frame.payload, compat_40ms=self.config.ws.compat_frames_40ms)
                if frame.tag == FRAME_MIC_REF:
                    mono = self.enhancer.process_3ch(frame.payload)
                else:
                    mono = frame.payload
                ticks = self.rebuffer.push(mono, seq=frame.seq or None, ts_ms=frame.ts_ms or None)
                for tick in ticks:
                    await self._send_audio_tick(tick)
            elif frame.tag in (FRAME_VOICE, FRAME_MUSIC):
                # клиент не должен присылать обратные кадры; игнорируем
                pass
        except FrameError as exc:
            self.metrics.inc("ws_frames_invalid_total")
            await self.send_ws_json({"type": "error", "code": exc.code, "message": exc.message})
            if self._ws is not None and not self._ws.closed:
                await self._ws.close(code=1009 if exc.code == "frame_too_large" else 1002, message=exc.code.encode())

    async def _send_audio_tick(self, tick: Any) -> None:
        if not self._audio_started:
            try:
                await self.host.audio_start()
                self._audio_started = True
            except Exception as exc:
                log.warning("host audio_start error: %s", exc)
        try:
            await self.host.audio_chunk(tick, self._tick_seq)
            self._tick_seq += 1
            self.metrics.inc("audio_ticks_sent_total")
        except Exception as exc:
            log.warning("host audio_chunk error: %s", exc)

    # ---------- host events ----------
    async def _on_query_text(self, text: str, session_id: str) -> None:
        task = asyncio.create_task(self.handle_text(text, source="asr"))
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _on_session_event(self, event: str, session_id: str) -> None:
        await self.send_ws_json({"type": "session_event", "event": event, "session_id": session_id})

    async def _on_assistant_result(self, result: dict[str, Any]) -> None:
        rid = str(result.get("id", ""))
        fut = self._pending_ha.get(rid)
        if fut is not None and not fut.done():
            fut.set_result(result)

    async def _on_tts_start(self, msg: dict[str, Any]) -> None:
        rid = str(msg.get("id", ""))
        await self.tts.on_start(rid, msg.get("sample_rate"))

    async def _on_tts_chunk(self, rid: str, samples: Any, is_last: bool) -> None:
        await self.tts.on_chunk(rid, samples, is_last)

    async def _on_tts_end(self, rid: str) -> None:
        await self.tts.on_end(rid)
        await self.send_ws_json({"type": "led", "state": "idle"})
        await self._schedule_voice_played_fallback(rid)

    async def _on_host_error(self, msg: dict[str, Any]) -> None:
        code = str(msg.get("code", "host_error"))
        rid = str(msg.get("id", ""))
        log.warning("host error: code=%s id=%s", code, rid)
        if code.startswith("tts") or rid in self._pending_text:
            self.metrics.inc("tts_errors_total")
            text = self._pending_text.get(rid)
            if text is not None:
                self.metrics.inc("text_fallbacks_total")
                self.text_sink.deliver(text, source="tts_fallback", delivery_id=rid)
                await self.send_ws_json({"type": "assistant_reply", "id": rid, "text": text, "source": "tts_fallback"})
            await self.send_ws_json({"type": "duck", "target": 1.0})
            await self.send_ws_json({"type": "led", "state": "idle"})

    async def _on_voice_played(self, timer: bool = False) -> None:
        self._voice_played_for_epoch = True
        await self.send_ws_json({"type": "duck", "target": 1.0})
        if timer:
            self.metrics.inc("voice_played_timer_total")
        else:
            self.metrics.inc("voice_played_total")
        if self._voice_timer and not self._voice_timer.done() and not timer:
            self._voice_timer.cancel()
            self._voice_timer = None
        try:
            await self.host.voice_played()
        except Exception as exc:
            log.debug("host voice_played error: %s", exc)

    async def _schedule_voice_played_fallback(self, rid: str) -> None:
        if self._voice_timer and not self._voice_timer.done():
            self._voice_timer.cancel()

        async def _timer() -> None:
            try:
                await asyncio.sleep(2.0)
                if not self._voice_played_for_epoch:
                    await self._on_voice_played(timer=True)
            except asyncio.CancelledError:
                pass

        self._voice_played_for_epoch = False
        self._voice_timer = asyncio.create_task(_timer())

    # ---------- routing / replies ----------
    def _new_id(self, prefix: str) -> str:
        self._req_counter += 1
        return f"{prefix}-{self._req_counter}"

    async def handle_text(self, text: str, *, source: str = "text") -> str:
        """Полный цикл: классификация → действие → текст → доставка → TTS."""
        self.metrics.inc("queries_total")
        t0 = time.perf_counter()
        intent = self.router.classify_with_cascade(
            text,
            llm_enabled=self.llm_enabled,
            fallback_general_on_ha_miss=self.config.llm.fallback_on_ha_miss,
        )
        log.info("[route] source=%s kind=%s external=%s reason=%s", source, intent.kind.value, intent.external, intent.reason)

        reply = ""
        reply_source = "system"
        if intent.kind == IntentKind.HOME_ASSISTANT:
            self.metrics.inc("ha_requests_total")
            reply, ok = await self._ask_ha(intent.query or text)
            if ok:
                reply_source = "ha"
            else:
                # каскад при промахе HA
                if self.llm_enabled and self.config.llm.fallback_on_ha_miss:
                    reply, reply_source = await self._ask_llm(text)
                else:
                    reply = reply or "Не получилось выполнить команду Home Assistant. Уточните, пожалуйста."
                    reply_source = "ha_fallback"
        elif intent.kind in (IntentKind.LOCAL_MUSIC_COMMAND, IntentKind.MUSIC_SEARCH):
            self.metrics.inc("music_commands_total")
            res = await self.music.handle_intent(intent)
            reply = str(res.get("text", "Готово"))
            reply_source = "music"
            if res.get("action") == "volume":
                await self.send_ws_json({"type": "volume", "delta": int(res.get("delta", 0))})
        elif intent.kind == IntentKind.GENERAL_QUERY:
            reply, reply_source = await self._ask_llm(intent.query or text)
        else:
            reply = "Уточните, пожалуйста, что вы хотите сделать?"
            reply_source = "clarify"

        rid = self._new_id("r")
        self._pending_text[rid] = reply
        self.text_sink.deliver(reply, source=reply_source, delivery_id=rid)
        await self.send_ws_json({"type": "assistant_reply", "id": rid, "text": reply, "source": reply_source})
        await self._speak(rid, reply, reply_source)
        self._pending_text.pop(rid, None)
        self.journal.log(
            kind=intent.kind.value,
            source=reply_source,
            model=self.config.llm.model if reply_source == "llm" else "",
            latency_ms=(time.perf_counter() - t0) * 1000,
            external=reply_source == "llm",
        )
        return reply

    async def _ask_ha(self, text: str) -> tuple[str, bool]:
        rid = self._new_id("ha")
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_ha[rid] = fut
        try:
            if not getattr(self.host, "connected", False):
                return "Home Assistant сейчас недоступен, попробуйте позже", False
            await self.host.text_request(rid, text)
            result = await asyncio.wait_for(fut, timeout=min(15.0, max(3.0, self.config.llm.timeout_s)))
            if result.get("unknown_function") or not result.get("tool_called", True):
                return str(result.get("text") or ""), False
            return str(result.get("text") or ""), True
        except asyncio.TimeoutError:
            try:
                await self.host.cancel(rid)
            except Exception:
                pass
            return "Home Assistant не ответил вовремя", False
        except Exception as exc:
            log.warning("HA request error: %s", exc)
            return "Home Assistant сейчас недоступен", False
        finally:
            self._pending_ha.pop(rid, None)

    async def _ask_llm(self, text: str) -> tuple[str, str]:
        if not self.llm_enabled:
            return "Внешний LLM не настроен, поэтому на общие вопросы я пока не отвечаю. " \
                   "Home Assistant и Яндекс Музыка работают.", "llm_disabled"
        self.metrics.inc("llm_requests_total")
        try:
            messages = [
                {"role": "system", "content": "Ты краткий голосовой ассистент. Отвечай по-русски, 1-2 предложения."},
                {"role": "user", "content": text},
            ]
            if hasattr(self.llm, "chat") and asyncio.iscoroutinefunction(getattr(self.llm, "chat", None)):
                resp = await asyncio.wait_for(self.llm.chat(messages), timeout=self.config.llm.timeout_s + 2)
                answer = resp.text if hasattr(resp, "text") else str(resp)
            else:
                answer = str(await asyncio.to_thread(self.llm.chat, messages))
            return answer.strip(), "llm"
        except LlmNotConfigured:
            return "Внешний LLM не настроен.", "llm_disabled"
        except (LlmError, asyncio.TimeoutError, Exception) as exc:
            self.metrics.inc("llm_errors_total")
            log.warning("LLM error: %s", type(exc).__name__)
            return "Не удалось получить ответ от внешнего сервиса, попробуйте позже.", "llm_error"

    async def _speak(self, rid: str, text: str, source: str) -> None:
        if self._ws is None or self._ws.closed:
            return
        self.metrics.inc("tts_requests_total")
        await self.send_ws_json({"type": "led", "state": "speaking"})
        await self.send_ws_json({"type": "duck", "target": self.config.audio.duck_level})
        try:
            await self.host.tts_request(rid, text)
        except Exception as exc:
            self.metrics.inc("tts_errors_total")
            self.metrics.inc("text_fallbacks_total")
            log.warning("TTS request error: %s", type(exc).__name__)
            self.text_sink.deliver(text, source="tts_fallback", delivery_id=rid)
            await self.send_ws_json({"type": "assistant_reply", "id": rid, "text": text, "source": "tts_fallback"})
            await self.send_ws_json({"type": "duck", "target": 1.0})
            await self.send_ws_json({"type": "led", "state": "idle"})

    # ---------- HTTP endpoints ----------
    async def http_health(self, request: web.Request) -> web.Response:
        return web.json_response(self.health_payload(), status=200)

    async def http_ready(self, request: web.Request) -> web.Response:
        ok = self.ready()
        return web.json_response({"ready": ok, "host_connected": bool(getattr(self.host, "connected", False))},
                                 status=200 if ok else 503)

    async def http_metrics(self, request: web.Request) -> web.Response:
        extra = self.rebuffer.stats.as_dict()
        extra["rebuffer_buffered_samples"] = self.rebuffer.buffered_samples()
        return web.Response(text=self.metrics.render_prometheus(extra), content_type="text/plain")

    async def http_last(self, request: web.Request) -> web.Response:
        item = self.text_sink.last()
        if not self.config.text.last_enabled:
            return web.json_response({"enabled": False}, status=404)
        if item is None:
            return web.json_response({"enabled": True, "item": None})
        return web.json_response({"enabled": True, "item": item})

    def build_app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/ws", self.handle_ws)
        app.router.add_get("/health", self.http_health)
        app.router.add_get("/ready", self.http_ready)
        app.router.add_get("/metrics", self.http_metrics)
        app.router.add_get("/last", self.http_last)

        async def _on_startup(_app: web.Application) -> None:
            await self.start()

        async def _on_cleanup(_app: web.Application) -> None:
            await self.stop()

        app.on_startup.append(_on_startup)
        app.on_cleanup.append(_on_cleanup)
        return app


async def run_servers(gateway: Gateway) -> None:
    app = gateway.build_app()
    runner = web.AppRunner(app)
    await runner.setup()
    ws_site = web.TCPSite(runner, gateway.config.ws.host, gateway.config.ws.port)
    await ws_site.start()
    health_app = web.Application()
    for path, handler in (
        ("/health", gateway.http_health),
        ("/ready", gateway.http_ready),
        ("/metrics", gateway.http_metrics),
        ("/last", gateway.http_last),
    ):
        health_app.router.add_get(path, handler)
    health_runner = web.AppRunner(health_app)
    await health_runner.setup()
    health_site = web.TCPSite(health_runner, gateway.config.health.host, gateway.config.health.port)
    await health_site.start()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass
    log.info("HTTP: ws :%d/ws, health :%d/health", gateway.config.ws.port, gateway.config.health.port)
    try:
        await stop.wait()
    finally:
        await health_runner.cleanup()
        await runner.cleanup()


def main() -> None:
    cfg = load_config(env_path=load_config.__globals__["ROOT"] / ".env")
    setup_logging(cfg.log_level, secrets=[cfg.ws.token, cfg.music.token, cfg.llm.api_key, cfg.text.ha_token])
    log.info("конфиг: ws_token=%s yandex=%s llm_key=%s", mask_secret(cfg.ws.token),
             mask_secret(cfg.music.token), mask_secret(cfg.llm.api_key))
    gateway = Gateway(cfg)
    asyncio.run(run_servers(gateway))


if __name__ == "__main__":
    main()
