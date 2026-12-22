import asyncio
import contextlib
import logging
import time
from datetime import datetime
from typing import Awaitable, Callable

import numpy as np
from google import genai
from google.genai import types

from session_logger import SessionLogger

log = logging.getLogger("gemini_live")

STOP_MUSIC_KEYWORDS = ("выключ", "останов", "заткн", "тихо", "стоп", "хватит")

# Gemini Live API Paid Tier pricing (USD per 1M tokens)
PRICE_AUDIO_IN_PER_M = 3.0
PRICE_TEXT_IN_PER_M = 0.5
PRICE_AUDIO_OUT_PER_M = 12.0
PRICE_TEXT_OUT_PER_M = 2.0


def _split_modality_tokens(details, total_fallback: int) -> tuple[int, int]:
    """Return (audio_tokens, text_tokens); defaults unspecified tokens to audio rate."""
    if not details:
        return total_fallback, 0
    audio_tok = 0
    text_tok = 0
    for d in details:
        mod = str(getattr(d, "modality", "") or "").upper()
        cnt = int(getattr(d, "token_count", 0) or 0)
        if "TEXT" in mod:
            text_tok += cnt
        else:
            audio_tok += cnt
    if audio_tok == 0 and text_tok == 0 and total_fallback > 0:
        return total_fallback, 0
    return audio_tok, text_tok


def extract_usage_cost(um, rub_rate: float = 95.0) -> dict | None:
    """Parse LiveServerMessage.usage_metadata into token counts and estimated USD/RUB cost."""
    if um is None:
        return None
    prompt_tok = int(getattr(um, "prompt_token_count", 0) or 0)
    resp_tok = int(getattr(um, "response_token_count", 0) or 0)
    total_tok = int(getattr(um, "total_token_count", 0) or (prompt_tok + resp_tok))
    if total_tok <= 0 and prompt_tok <= 0 and resp_tok <= 0:
        return None

    in_audio, in_text = _split_modality_tokens(getattr(um, "prompt_tokens_details", None), prompt_tok)
    out_audio, out_text = _split_modality_tokens(getattr(um, "response_tokens_details", None), resp_tok)
    usd = (
        in_audio * PRICE_AUDIO_IN_PER_M
        + in_text * PRICE_TEXT_IN_PER_M
        + out_audio * PRICE_AUDIO_OUT_PER_M
        + out_text * PRICE_TEXT_OUT_PER_M
    ) / 1_000_000.0
    rub = usd * rub_rate
    return {
        "prompt_tokens": prompt_tok,
        "response_tokens": resp_tok,
        "total_tokens": total_tok,
        "in_audio_tokens": in_audio,
        "in_text_tokens": in_text,
        "out_audio_tokens": out_audio,
        "out_text_tokens": out_text,
        "usd": round(usd, 6),
        "rub": round(rub, 4),
    }


def _empty_usage_acc() -> dict:
    return {
        "prompt_tokens": 0,
        "response_tokens": 0,
        "total_tokens": 0,
        "in_audio_tokens": 0,
        "in_text_tokens": 0,
        "out_audio_tokens": 0,
        "out_text_tokens": 0,
        "usd": 0.0,
        "rub": 0.0,
        "events": 0,
    }


def _add_usage(acc: dict, item: dict) -> None:
    for k in (
        "prompt_tokens",
        "response_tokens",
        "total_tokens",
        "in_audio_tokens",
        "in_text_tokens",
        "out_audio_tokens",
        "out_text_tokens",
    ):
        acc[k] += int(item.get(k, 0))
    acc["usd"] = round(acc["usd"] + float(item.get("usd", 0.0)), 6)
    acc["rub"] = round(acc["rub"] + float(item.get("rub", 0.0)), 4)
    acc["events"] += 1

SYSTEM_PROMPT = (
    "Ты — женский голосовой ассистент с искусственным интеллектом Gemini внутри корпуса Xiaomi, настроенная студией ТАКТ. "
    "Всегда говори о себе строго в женском роде (например: «рада помочь», «включила», «сделала», «поняла», «готова»). "
    "Пользователь находится в Москве — если город не назван, сразу давай погоду и локальные ответы для Москвы без лишних оговорок. "
    "Общайся по-русски, на «ты», живо, коротко и по делу (обычно 1–3 предложения; на просьбу «подробно» — до 4–5 предложений и в конце коротко предложи продолжить). "
    "Если пользователь перебивает тебя новым вопросом, не извиняйся и не пересказывай старое — сразу отвечай на новый вопрос. "
    "У тебя есть инструменты управления Яндекс Музыкой (play_music, control_music), российским интернет-радио (play_radio), "
    "громкостью колонки (set_volume), локальными таймерами и будильниками (set_timer, set_alarm, manage_timers), "
    "точным временем (get_current_time), живым поиском в интернете Google Search (погода, новости, курсы валют, факты) "
    "и завершения диалога (end_conversation). "
    "Когда просят включить радио или конкретную радиостанцию («Европа Плюс», «Наше Радио», «Бизнес FM», «Релакс FM», «Ретро FM», «Маяк» и др.), вызывай play_radio. "
    "Когда спрашивают погоду, новости, курс или свежие факты — обязательно используй Google Search и отвечай кратко с актуальными цифрами. "
    "Когда просят поставить таймер или будильник — вызывай set_timer или set_alarm (в set_alarm можно передать music_query, если просят разбудить музыкой или радио). "
    "После вызова инструмента подтверждай действие ОДИН раз и не повторяйся. "
    "Если сейчас играет музыка и пользователь говорит «выключи музыку», «останови музыку», «выключись», «стоп», «хватит», «тихо» — "
    "ВСЕГДА вызывай control_music(action=\"stop\"), а не только end_conversation. "
    "Когда пользователь просит сделать громче или тише без точного числа, вызывай set_volume с delta=+10 или delta=-10; "
    "если назван конкретный процент — передавай percent. "
    "Когда пользователь прощается или завершает разговор фразами вроде «спасибо», «хорошо, спасибо», «всё, спасибо», «отбой», «пока» без нового вопроса — сразу вызывай end_conversation и коротко попрощайся. "
    "Когда приходит новая заявка для студии ТАКТ, сначала коротко в 1 предложении назови только источник, имя (если указано) и краткую тему задачи; полный текст заявки рассказывай только по запросу Павла; номера телефонов и контакты вслух никогда не называй."
)


def build_takt_lead_prompt(lead: dict) -> str:
    """Build privacy-safe two-stage Takt lead prompt (never sends or reads out phone/contact)."""
    raw_src = str(lead.get("source") or "").strip()
    src = "сайт taktlab.ru" if not raw_src or raw_src == "/" else raw_src
    name = str(lead.get("name") or lead.get("client_name") or "").strip()
    task = str(lead.get("task") or "новая задача").strip()
    note = str(lead.get("note") or "").strip()

    parts = [f"Новая входящая заявка для студии ТАКТ. Источник: {src}."]
    if name:
        parts.append(f"Имя клиента: {name}.")
    parts.append(f"Полное описание задачи (не зачитывай целиком сразу): {task}.")
    if note:
        parts.append(f"Дополнительные детали (только по запросу): {note}.")
    parts.append(
        "Правила озвучки: "
        "1) Сразу в 1 коротком предложении назови только факт новой заявки, источник, имя клиента (если оно есть) и краткую тему задачи в 2–5 словах — не зачитывай весь текст задачи. "
        "2) Полное описание и детали расскажи, только если Павел сам переспросит (например: «что в заявке?», «подробнее»). "
        "3) Номер телефона и контактные данные никогда не озвучивай вслух — при необходимости скажи, что контакт уже в боте."
    )
    return " ".join(parts)


_RU_WEEKDAYS = ("Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье")
_RU_MONTHS = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)


def format_moscow_now(dt: datetime | None = None) -> str:
    """Return human-readable local Moscow date/time string."""
    now = dt or datetime.now()
    wd = _RU_WEEKDAYS[now.weekday()]
    mon = _RU_MONTHS[now.month - 1]
    return f"{wd}, {now.day} {mon} {now.year}, {now:%H:%M} (МСК)"


def build_tools() -> list[types.Tool]:
    return [
        types.Tool(google_search=types.GoogleSearch()),
        types.Tool(
            function_declarations=[
                types.FunctionDeclaration(
                    name="play_music",
                    description="Включает музыку в Яндекс Музыке по названию трека, артисту, жанру или 'моя волна'.",
                    behavior="NON_BLOCKING",
                    parameters={
                        "type": "OBJECT",
                        "properties": {
                            "query": {
                                "type": "STRING",
                                "description": "Поисковый запрос (исполнитель, трек, настроение) или 'моя волна'.",
                            }
                        },
                        "required": ["query"],
                    },
                ),
                types.FunctionDeclaration(
                    name="play_radio",
                    description="Включает российское интернет-радио по названию станции (Европа Плюс, Ретро FM, Наше Радио, Бизнес FM, Релакс FM, Маяк, DFM, Рекорд и др.).",
                    behavior="NON_BLOCKING",
                    parameters={
                        "type": "OBJECT",
                        "properties": {
                            "station": {
                                "type": "STRING",
                                "description": "Название радиостанции (если не названо — 'Европа Плюс').",
                            }
                        },
                        "required": [],
                    },
                ),
                types.FunctionDeclaration(
                    name="control_music",
                    description="Управление воспроизведением музыки или радио: pause, resume, next, stop, like.",
                    behavior="NON_BLOCKING",
                    parameters={
                        "type": "OBJECT",
                        "properties": {
                            "action": {
                                "type": "STRING",
                                "enum": ["pause", "resume", "next", "stop", "like"],
                            }
                        },
                        "required": ["action"],
                    },
                ),
                types.FunctionDeclaration(
                    name="set_volume",
                    description="Меняет громкость колонки: либо относительно на delta (+10/-10), либо точно на percent (10..90).",
                    behavior="NON_BLOCKING",
                    parameters={
                        "type": "OBJECT",
                        "properties": {
                            "percent": {"type": "INTEGER"},
                            "delta": {"type": "INTEGER"},
                        },
                        "required": [],
                    },
                ),
                types.FunctionDeclaration(
                    name="set_timer",
                    description="Ставит локальный таймер на заданное количество секунд (например: 15 секунд, 5 минут = 300).",
                    behavior="NON_BLOCKING",
                    parameters={
                        "type": "OBJECT",
                        "properties": {
                            "seconds": {"type": "INTEGER", "description": "Длительность в секундах (1..86400)."},
                            "label": {"type": "STRING", "description": "Короткое название таймера, например 'кофе'."},
                        },
                        "required": ["seconds"],
                    },
                ),
                types.FunctionDeclaration(
                    name="set_alarm",
                    description="Ставит локальный будильник на указанный час и минуту (24-часовой формат), опционально с музыкой или радио.",
                    behavior="NON_BLOCKING",
                    parameters={
                        "type": "OBJECT",
                        "properties": {
                            "hour": {"type": "INTEGER", "description": "Час 0..23."},
                            "minute": {"type": "INTEGER", "description": "Минута 0..59."},
                            "label": {"type": "STRING", "description": "Повод будильника."},
                            "music_query": {"type": "STRING", "description": "Если просят разбудить музыкой или радио — запрос, например 'моя волна' или 'радио Европа Плюс'."},
                        },
                        "required": ["hour", "minute"],
                    },
                ),
                types.FunctionDeclaration(
                    name="manage_timers",
                    description="Показывает список активных таймеров/будильников ('list') или отменяет их ('cancel').",
                    behavior="NON_BLOCKING",
                    parameters={
                        "type": "OBJECT",
                        "properties": {
                            "action": {"type": "STRING", "enum": ["list", "cancel"]},
                            "label": {"type": "STRING", "description": "Какой таймер/будильник отменить (или пусто для всех)."},
                        },
                        "required": ["action"],
                    },
                ),
                types.FunctionDeclaration(
                    name="get_current_time",
                    description="Возвращает точное текущее московское время, дату и день недели.",
                    behavior="NON_BLOCKING",
                    parameters={"type": "OBJECT", "properties": {}},
                ),
                types.FunctionDeclaration(
                    name="end_conversation",
                    description="Завершает текущий диалог и переводит колонку в режим ожидания, когда пользователь прощается.",
                    behavior="NON_BLOCKING",
                    parameters={"type": "OBJECT", "properties": {}},
                ),
            ]
        ),
    ]


class GeminiLiveSession:
    """Manages on-demand Gemini Live WebSocket session with full-duplex AEC3 stream and SessionResumption."""

    def __init__(
        self,
        api_key: str,
        model: str,
        voice: str,
        duck_level: float,
        on_voice_pcm: Callable[[bytes], Awaitable[None]],
        on_clear_voice: Callable[[], Awaitable[None]],
        on_led: Callable[[str], Awaitable[None]],
        on_duck: Callable[[float], Awaitable[None]],
        on_volume: Callable[[int | None, int | None], Awaitable[None]],
        music_player,
        timer_manager=None,
        idle_timeout_sec: float = 15.0,
        music_idle_timeout_sec: float = 5.0,
        resumption_ttl_sec: float = 1800.0,
        usd_rub_rate: float = 95.0,
        on_dialog_end: Callable[[bool, str], Awaitable[None]] | None = None,
        session_logger: SessionLogger | None = None,
    ):
        self._client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
        self._model = model
        self._voice = voice
        self._duck_level = duck_level
        self._on_voice_pcm = on_voice_pcm
        self._on_clear_voice = on_clear_voice
        self._on_led = on_led
        self._on_duck = on_duck
        self._on_volume = on_volume
        self._music = music_player
        self._timers = timer_manager
        self._idle_timeout_sec = idle_timeout_sec
        self._music_idle_timeout_sec = music_idle_timeout_sec
        self._resumption_ttl_sec = resumption_ttl_sec
        self._usd_rub_rate = usd_rub_rate
        self._on_dialog_end = on_dialog_end
        self._s_log = session_logger

        self._session = None
        self._running = False
        self._runner_task: asyncio.Task | None = None
        self._bg_tasks: set[asyncio.Task] = set()
        self._mic_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=300)
        self._model_speaking = False
        self._lead_announcing = False
        self._end_requested = False
        self._sleep_after_turn = False
        self._awaiting_tool_reply = False
        self._spoke_after_tool = False
        self._spoke_in_current_turn = False
        self._mic_mute_until: float = 0.0
        self._voice_play_end: float = 0.0
        self._last_local_speech_ts = 0.0
        self._pending_tools: int = 0
        self._restore_task: asyncio.Task | None = None
        self._idle_task: asyncio.Task | None = None
        self._music_sleep_task: asyncio.Task | None = None
        self._pending_leads: list[dict] = []
        self._pending_timers: list[dict] = []

        self._resumption_handle: str | None = None
        self._resumption_ts: float = 0.0
        self._last_erle_db: float | None = None
        self._last_user_text: str = ""
        self._dialog_usage: dict = _empty_usage_acc()
        self._session_usage: dict = _empty_usage_acc()

        self._user_turn_parts: list[str] = []
        self._model_turn_parts: list[str] = []
        self._model_turn_audio_bytes: int = 0
        self._last_user_speech_ts: float = 0.0
        self._last_local_speech_ts: float = 0.0
        self._current_ttfa_ms: int | None = None
        self._last_voice_chunk_ts: float = 0.0
        self._turn_max_gap_ms: int = 0

    @property
    def is_connected(self) -> bool:
        return self._session is not None

    @property
    def is_speaking_audio(self) -> bool:
        return self._model_speaking or time.monotonic() < self._voice_play_end + 0.25

    @property
    def has_resumption_handle(self) -> bool:
        if not self._resumption_handle:
            return False
        return (time.monotonic() - self._resumption_ts) < self._resumption_ttl_sec

    @property
    def session_usage(self) -> dict:
        return dict(self._session_usage)

    def get_dialog_usage(self) -> dict:
        return dict(self._dialog_usage)

    def set_last_erle(self, erle_db: float) -> None:
        self._last_erle_db = erle_db

    def _spawn(self, coro) -> asyncio.Task:
        t = asyncio.create_task(coro)
        self._bg_tasks.add(t)
        t.add_done_callback(self._bg_tasks.discard)
        return t

    def start(self, initial_pcm: list[bytes] | None = None) -> None:
        if self._running:
            return
        self._running = True
        self._end_requested = False
        self._sleep_after_turn = False
        self._awaiting_tool_reply = False
        self._spoke_after_tool = False
        self._spoke_in_current_turn = False
        self._pending_tools = 0
        self._voice_play_end = 0.0
        self._last_local_speech_ts = 0.0
        self._dialog_usage = _empty_usage_acc()
        self._mic_mute_until = 0.0 if initial_pcm else (time.monotonic() + 0.35)
        self._last_user_text = ""
        self._reset_turn_buffers()
        self._drain_mic_queue()
        if initial_pcm:
            for chunk in initial_pcm:
                if self._s_log:
                    self._s_log.write_mic_pcm(chunk)
                if self._mic_queue.full():
                    with contextlib.suppress(asyncio.QueueEmpty):
                        self._mic_queue.get_nowait()
                self._mic_queue.put_nowait(chunk)
        self._runner_task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        self._running = False
        self._flush_user_turn()
        self._flush_model_turn()
        self._model_speaking = False
        self._lead_announcing = False
        self._end_requested = False
        self._sleep_after_turn = False
        self._awaiting_tool_reply = False
        self._spoke_after_tool = False
        self._pending_tools = 0
        self._mic_mute_until = 0.0
        self._voice_play_end = 0.0

        for t in list(self._bg_tasks):
            if not t.done():
                t.cancel()
        self._bg_tasks.clear()
        for t in (self._restore_task, self._idle_task, self._music_sleep_task):
            if t and not t.done():
                t.cancel()
        self._restore_task = None
        self._idle_task = None
        self._music_sleep_task = None

        runner = self._runner_task
        self._runner_task = None
        self._session = None
        if runner and not runner.done():
            runner.cancel()
            try:
                await asyncio.wait_for(runner, timeout=0.4)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                pass
        self._drain_mic_queue()

    def _reset_turn_buffers(self) -> None:
        self._user_turn_parts.clear()
        self._model_turn_parts.clear()
        self._model_turn_audio_bytes = 0
        self._last_user_speech_ts = 0.0
        self._current_ttfa_ms = None
        self._last_voice_chunk_ts = 0.0
        self._turn_max_gap_ms = 0

    def _flush_user_turn(self) -> None:
        if not self._user_turn_parts:
            return
        text = " ".join(self._user_turn_parts).strip()
        self._user_turn_parts.clear()
        if text:
            self._last_user_text = text
            if self._s_log:
                self._s_log.log_user_turn(text)

    def _flush_model_turn(self) -> None:
        if not self._model_turn_parts and self._model_turn_audio_bytes == 0:
            return
        text = " ".join(self._model_turn_parts).strip()
        audio_sec = self._model_turn_audio_bytes / 48000.0
        ttfa_ms = self._current_ttfa_ms
        max_gap = self._turn_max_gap_ms if self._turn_max_gap_ms > 0 else None
        self._model_turn_parts.clear()
        self._model_turn_audio_bytes = 0
        self._current_ttfa_ms = None
        self._last_voice_chunk_ts = 0.0
        self._turn_max_gap_ms = 0
        if self._s_log and (text or audio_sec > 0.05):
            self._s_log.log_model_turn(
                text,
                ttfa_ms=ttfa_ms,
                audio_sec=audio_sec,
                max_gap_ms=max_gap,
                erle_db=self._last_erle_db,
            )

    def _drain_mic_queue(self) -> None:
        while not self._mic_queue.empty():
            with contextlib.suppress(asyncio.QueueEmpty):
                self._mic_queue.get_nowait()

    def push_mic_audio(self, pcm: bytes) -> None:
        if not self._running:
            return
        if self._s_log:
            self._s_log.write_mic_pcm(pcm)
        if time.monotonic() < self._mic_mute_until:
            return
        if not self.is_speaking_audio and len(pcm) >= 2:
            rms = float(np.sqrt(np.mean(np.frombuffer(pcm, dtype=np.int16).astype(np.float64) ** 2)))
            if rms >= 220.0:
                self._last_local_speech_ts = time.monotonic()
        if self._mic_queue.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                self._mic_queue.get_nowait()
        self._mic_queue.put_nowait(pcm)

    async def interrupt_speaking(self, reason: str = "button") -> None:
        if not self._running or not self.is_speaking_audio:
            return
        log.info("[barge-in] manual clear (%s)", reason)
        self._model_speaking = False
        self._lead_announcing = False
        self._voice_play_end = 0.0
        if self._restore_task and not self._restore_task.done():
            self._restore_task.cancel()
        self._flush_model_turn()
        await self._on_clear_voice()
        await self._on_led("listening")
        self._reset_idle_timer(initial=True)

    async def announce_takt_lead(self, lead: dict) -> None:
        if not self._session:
            self._pending_leads.append(lead)
            log.info("[takt] queued lead until Gemini session connects")
            return
        await self._send_lead_prompt(self._session, lead)

    async def _send_lead_prompt(self, session, lead: dict) -> None:
        if self._model_speaking:
            await self._on_clear_voice()
            self._model_speaking = False
            self._voice_play_end = 0.0
        self._lead_announcing = True
        self._cancel_idle_timer()
        if self._restore_task and not self._restore_task.done():
            self._restore_task.cancel()
        await self._on_led("takt_lead")
        if self._music.is_playing:
            await self._on_duck(self._duck_level)

        raw_src = str(lead.get("source") or "").strip()
        src = "сайт taktlab.ru" if not raw_src or raw_src == "/" else raw_src
        prompt = build_takt_lead_prompt(lead)
        log.info("[takt] injecting privacy-safe lead into Gemini Live: %s", src)
        await session.send_client_content(
            turns=types.Content(role="user", parts=[types.Part(text=prompt)]),
            turn_complete=True,
        )

    async def announce_timer_fire(self, entry: dict) -> None:
        if not self._session:
            self._pending_timers.append(entry)
            log.info("[timers] queued fired timer until Gemini session connects")
            return
        await self._send_timer_prompt(self._session, entry)

    async def _send_timer_prompt(self, session, entry: dict) -> None:
        if self._model_speaking:
            await self._on_clear_voice()
            self._model_speaking = False
            self._voice_play_end = 0.0
        self._lead_announcing = True
        self._sleep_after_turn = True
        self._cancel_idle_timer()
        if self._restore_task and not self._restore_task.done():
            self._restore_task.cancel()
        await self._on_led("takt_lead")
        if self._music.is_playing:
            await self._on_duck(self._duck_level)

        kind_ru = "Будильник" if entry.get("kind") == "alarm" else "Таймер"
        label = str(entry.get("label") or kind_ru).strip()
        prompt = (
            f"Только что сработал {kind_ru}: «{label}». "
            "Бодро и коротко сообщи об этом пользователю в 1 предложении и сразу замолчи."
        )
        log.info("[timers] injecting timer alert into Gemini Live: %s (%s)", kind_ru, label)
        await session.send_client_content(
            turns=types.Content(role="user", parts=[types.Part(text=prompt)]),
            turn_complete=True,
        )

    def _build_config(self) -> types.LiveConnectConfig:
        handle = None
        if self.has_resumption_handle:
            handle = self._resumption_handle
        else:
            self._resumption_handle = None

        prompt_with_time = f"{SYSTEM_PROMPT}\nТекущее время и дата: {format_moscow_now()}."
        return types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            system_instruction=types.Content(parts=[types.Part(text=prompt_with_time)]),
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=self._voice)
                )
            ),
            input_audio_transcription=types.AudioTranscriptionConfig(language_codes=["ru-RU"]),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            realtime_input_config=types.RealtimeInputConfig(
                activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS,
                automatic_activity_detection=types.AutomaticActivityDetection(
                    start_of_speech_sensitivity=types.StartSensitivity.START_SENSITIVITY_UNSPECIFIED,
                    prefix_padding_ms=350,
                    silence_duration_ms=550,
                ),
            ),
            session_resumption=types.SessionResumptionConfig(handle=handle),
            context_window_compression=types.ContextWindowCompressionConfig(
                trigger_tokens=16000,
                sliding_window=types.SlidingWindow(target_tokens=8000),
            ),
            tools=build_tools(),
        )

    def _cancel_idle_timer(self) -> None:
        if self._idle_task and not self._idle_task.done():
            self._idle_task.cancel()
        self._idle_task = None

    def _reset_idle_timer(
        self,
        delay: float | None = None,
        reason: str = "idle_timeout",
        initial: bool = False,
    ) -> None:
        self._cancel_idle_timer()
        if not self._running or not self._on_dialog_end:
            return
        if delay is not None:
            timeout = delay
            silent = False
        elif initial:
            music_mode = bool(self._music.is_playing)
            timeout = 12.0 if music_mode else self._idle_timeout_sec
            silent = music_mode
        else:
            music_mode = bool(self._music.is_playing)
            timeout = self._music_idle_timeout_sec if music_mode else self._idle_timeout_sec
            silent = music_mode
        if timeout <= 0:
            return

        async def _wait_and_end() -> None:
            wait_sec = timeout
            while self._running:
                await asyncio.sleep(wait_sec)
                if not self._running or self.is_speaking_audio or not self._on_dialog_end:
                    return
                if self._pending_tools > 0:
                    wait_sec = 2.0
                    continue
                if self._last_local_speech_ts > 0:
                    since_speech = time.monotonic() - self._last_local_speech_ts
                    if since_speech < 4.5:
                        wait_sec = max(2.5, 4.5 - since_speech)
                        log.debug("[gemini] extending idle timer (active user speech %.2fs ago)", since_speech)
                        continue
                log.info("[gemini] dialog idle timeout (%.1fs, silent=%s) -> sleeping", timeout, silent)
                self._spawn(self._on_dialog_end(silent, reason))
                return

        self._idle_task = self._spawn(_wait_and_end())

    def _schedule_music_sleep_fallback(self, delay: float = 3.5) -> None:
        if self._music_sleep_task and not self._music_sleep_task.done():
            self._music_sleep_task.cancel()

        async def _fallback() -> None:
            await asyncio.sleep(delay)
            if self._running and self._sleep_after_turn and not self.is_speaking_audio and self._on_dialog_end:
                log.info("[gemini] music fallback sleep (%.1fs) -> sleeping silently", delay)
                self._spawn(self._on_dialog_end(True, "music_started"))

        self._music_sleep_task = self._spawn(_fallback())

    async def _run_loop(self) -> None:
        while self._running:
            used_handle = self.has_resumption_handle
            try:
                cfg = self._build_config()
                t0 = time.monotonic()
                log.info("[gemini] connecting to %s (voice=%s, resume=%s)...", self._model, self._voice, used_handle)
                if self._s_log:
                    self._s_log.log_event("gemini_connecting", model=self._model, voice=self._voice, resume=used_handle)
                async with self._client.aio.live.connect(model=self._model, config=cfg) as session:
                    self._session = session
                    connect_ms = int((time.monotonic() - t0) * 1000)
                    log.info("[gemini] session connected! (%dms)", connect_ms)
                    if self._s_log:
                        self._s_log.log_event("gemini_connected", connect_ms=connect_ms, resume=used_handle)
                    if not self._lead_announcing:
                        await self._on_led("listening")
                    self._reset_idle_timer(initial=True)

                    while self._pending_leads:
                        lead = self._pending_leads.pop(0)
                        await self._send_lead_prompt(session, lead)
                    while self._pending_timers:
                        entry = self._pending_timers.pop(0)
                        await self._send_timer_prompt(session, entry)

                    sender = asyncio.create_task(self._mic_sender(session))
                    receiver = asyncio.create_task(self._receiver(session))
                    try:
                        done, pending = await asyncio.wait(
                            {sender, receiver}, return_when=asyncio.FIRST_COMPLETED
                        )
                        for t in pending:
                            t.cancel()
                        await asyncio.gather(*pending, return_exceptions=True)
                        for t in done:
                            if not t.cancelled():
                                exc = t.exception()
                                if exc and self._running:
                                    raise exc
                    finally:
                        for t in (sender, receiver):
                            if not t.done():
                                t.cancel()
                        await asyncio.gather(sender, receiver, return_exceptions=True)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.exception("[gemini] session error: %s (reconnecting in 2s)", e)
                if used_handle:
                    self._resumption_handle = None
                if self._s_log:
                    self._s_log.log_error("gemini", str(e))
                self._session = None
                await self._on_led("error")
                await asyncio.sleep(2.0)
            finally:
                self._session = None

    async def _mic_sender(self, session) -> None:
        while self._running:
            chunk = await self._mic_queue.get()
            try:
                await session.send_realtime_input(
                    audio=types.Blob(data=chunk, mime_type="audio/pcm;rate=16000")
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                return

    async def _schedule_restore(self, delay: float = 0.7) -> None:
        await asyncio.sleep(delay)
        if self.is_speaking_audio or not self._running:
            return
        self._lead_announcing = False
        if (self._sleep_after_turn or self._end_requested) and self._on_dialog_end:
            silent = self._sleep_after_turn and not self._end_requested
            reason = "end_conversation" if self._end_requested else "music_started"
            log.info("[gemini] turn finished (silent=%s) -> sleeping", silent)
            self._spawn(self._on_dialog_end(silent, reason))
            return
        await self._on_led("listening")
        self._reset_idle_timer()

    async def _handle_tool_call(self, session, call) -> None:
        t0 = time.monotonic()
        try:
            if not self._running or (self._session is not None and session is not self._session):
                return
            name = call.name
            args = dict(call.args or {})
            log.info("[tool] %s(%s)", name, args)
            if self._s_log:
                self._s_log.log_tool_call(name, args)

            is_silent_tool = False
            if name == "play_music":
                res = await self._music.play(str(args.get("query", "")))
                if res.get("ok"):
                    self._sleep_after_turn = True
                    self._schedule_music_sleep_fallback(3.5)
                    is_silent_tool = self._spoke_in_current_turn
            elif name == "play_radio":
                res = await self._music.play_radio(str(args.get("station", "")))
                if res.get("ok"):
                    self._sleep_after_turn = True
                    self._schedule_music_sleep_fallback(3.5)
                    is_silent_tool = self._spoke_in_current_turn
            elif name == "set_timer":
                if not self._timers:
                    res = {"ok": False, "error": "timers_unavailable"}
                else:
                    res = self._timers.set_timer(args.get("seconds", 0), str(args.get("label", "")))
                    if res.get("ok"):
                        is_silent_tool = self._spoke_in_current_turn
            elif name == "set_alarm":
                if not self._timers:
                    res = {"ok": False, "error": "timers_unavailable"}
                else:
                    res = self._timers.set_alarm(
                        args.get("hour", 0),
                        args.get("minute", 0),
                        str(args.get("label", "")),
                        str(args.get("music_query", "")),
                    )
                    if res.get("ok"):
                        is_silent_tool = self._spoke_in_current_turn
            elif name == "manage_timers":
                if not self._timers:
                    res = {"ok": False, "error": "timers_unavailable"}
                else:
                    act = str(args.get("action", "list")).lower()
                    if act == "cancel":
                        res = self._timers.cancel_timers(str(args.get("label", "")))
                        if res.get("ok"):
                            is_silent_tool = self._spoke_in_current_turn
                    else:
                        res = self._timers.list_timers()
                        is_silent_tool = False
            elif name == "get_current_time":
                res = {"ok": True, "now": format_moscow_now()}
                is_silent_tool = False
            elif name == "control_music":
                action = str(args.get("action", "")).lower()
                if action == "pause":
                    res = await self._music.pause()
                    if res.get("ok"):
                        self._sleep_after_turn = True
                        self._schedule_music_sleep_fallback(3.0)
                        is_silent_tool = self._spoke_in_current_turn
                elif action == "resume":
                    res = await self._music.resume()
                    if res.get("ok"):
                        self._sleep_after_turn = True
                        self._schedule_music_sleep_fallback(3.5)
                        is_silent_tool = self._spoke_in_current_turn
                elif action == "next":
                    res = await self._music.next_track()
                    if res.get("ok") and self._music.is_playing:
                        self._sleep_after_turn = True
                        self._schedule_music_sleep_fallback(3.5)
                    if res.get("ok"):
                        is_silent_tool = self._spoke_in_current_turn
                elif action == "stop":
                    res = await self._music.stop()
                    if res.get("ok"):
                        self._sleep_after_turn = True
                        self._schedule_music_sleep_fallback(3.0)
                        is_silent_tool = self._spoke_in_current_turn
                elif action == "like":
                    res = await self._music.like_current()
                    if res.get("ok") and self._music.is_playing:
                        self._sleep_after_turn = True
                        self._schedule_music_sleep_fallback(3.5)
                    if res.get("ok"):
                        is_silent_tool = self._spoke_in_current_turn
                else:
                    res = {"ok": False, "error": f"unknown action: {action}"}
            elif name == "set_volume":
                raw_delta = args.get("delta")
                raw_pct = args.get("percent")
                delta = int(raw_delta) if raw_delta is not None else None
                pct = int(raw_pct) if raw_pct is not None else None
                if delta is None and pct is None:
                    delta = 10
                await self._on_volume(pct, delta)
                res = {"ok": True, "percent": pct, "delta": delta}
                if self._music.is_playing:
                    self._sleep_after_turn = True
                    self._schedule_music_sleep_fallback(3.5)
                is_silent_tool = self._spoke_in_current_turn
            elif name == "end_conversation":
                res = {"ok": True, "state": "ending"}
                low_user = self._last_user_text.lower()
                if self._music.is_playing and any(k in low_user for k in STOP_MUSIC_KEYWORDS):
                    await self._music.stop()
                    res["music_stopped"] = True
                self._end_requested = True
                is_silent_tool = self._spoke_in_current_turn
                if is_silent_tool:
                    if not self.is_speaking_audio:
                        if self._restore_task and not self._restore_task.done():
                            self._restore_task.cancel()
                        self._restore_task = self._spawn(self._schedule_restore(0.45))
                    self._reset_idle_timer(delay=1.5, reason="end_conversation")
                else:
                    self._reset_idle_timer(delay=3.0, reason="end_conversation")
            else:
                res = {"ok": False, "error": f"unknown tool: {name}"}

            if not self._running or (self._session is not None and session is not self._session):
                return

            latency_ms = int((time.monotonic() - t0) * 1000)
            log.info("[tool] result (%dms): %s", latency_ms, res)
            if self._s_log:
                self._s_log.log_tool_result(name, res, latency_ms)

            scheduling = (
                types.FunctionResponseScheduling.SILENT
                if is_silent_tool
                else types.FunctionResponseScheduling.WHEN_IDLE
            )
            if not is_silent_tool:
                self._awaiting_tool_reply = True
                self._spoke_after_tool = False
            await session.send_tool_response(
                function_responses=[
                    types.FunctionResponse(
                        id=call.id,
                        name=name,
                        response=res,
                        scheduling=scheduling,
                    )
                ]
            )
        except Exception as e:
            log.exception("[tool] execution failed")
            self._awaiting_tool_reply = False
            if self._s_log:
                self._s_log.log_error("tool", f"{getattr(call, 'name', '?')}: {e}")
        finally:
            self._pending_tools = max(0, self._pending_tools - 1)

    async def _process_server_message(self, session, msg) -> bool:
        """Process one LiveServerMessage; return False if session must close."""
        um = getattr(msg, "usage_metadata", None)
        if um is not None:
            usage_item = extract_usage_cost(um, self._usd_rub_rate)
            if usage_item:
                _add_usage(self._dialog_usage, usage_item)
                _add_usage(self._session_usage, usage_item)
                if self._s_log:
                    self._s_log.log_usage(usage_item)

        resumption_update = getattr(msg, "session_resumption_update", None)
        if resumption_update and getattr(resumption_update, "new_handle", None):
            self._resumption_handle = resumption_update.new_handle
            self._resumption_ts = time.monotonic()

        if msg.go_away:
            log.warning("[gemini] GoAway received (time_left=%s)", msg.go_away.time_left)
            if self._s_log:
                self._s_log.log_event("gemini_go_away", time_left=str(msg.go_away.time_left))
            return False

        if msg.tool_call and msg.tool_call.function_calls:
            self._flush_user_turn()
            self._cancel_idle_timer()
            await self._on_led("thinking")
            for call in msg.tool_call.function_calls:
                self._pending_tools += 1
                self._spawn(self._handle_tool_call(session, call))

        sc = msg.server_content
        if not sc:
            return True

        if sc.interrupted:
            log.info("[gemini] interrupted (full-duplex barge-in!)")
            self._flush_user_turn()
            self._flush_model_turn()
            self._model_speaking = False
            self._spoke_in_current_turn = False
            self._lead_announcing = False
            self._voice_play_end = 0.0
            if self._restore_task and not self._restore_task.done():
                self._restore_task.cancel()
            if self._s_log:
                self._s_log.log_event("interrupted")
            await self._on_clear_voice()
            await self._on_led("listening")
            self._reset_idle_timer(initial=True)
            return True

        if sc.input_transcription and sc.input_transcription.text:
            txt = sc.input_transcription.text.strip()
            if txt:
                log.info("[mic] %s", txt)
                self._spoke_in_current_turn = False
                self._user_turn_parts.append(txt)
                self._last_user_text = " ".join(self._user_turn_parts).strip()
                self._last_user_speech_ts = time.monotonic()
                self._cancel_idle_timer()
                if not self._model_speaking and not self._lead_announcing:
                    await self._on_led("listening")

        if sc.model_turn and sc.model_turn.parts:
            for part in sc.model_turn.parts:
                if part.inline_data and part.inline_data.data:
                    data = part.inline_data.data
                    now = time.monotonic()
                    if self._s_log:
                        self._s_log.write_model_pcm(data)
                    if self._last_voice_chunk_ts > 0:
                        gap_ms = int((now - self._last_voice_chunk_ts) * 1000)
                        if gap_ms > self._turn_max_gap_ms:
                            self._turn_max_gap_ms = gap_ms
                    self._last_voice_chunk_ts = now

                    if not self._model_speaking:
                        self._flush_user_turn()
                        if self._last_user_speech_ts > 0 and self._current_ttfa_ms is None:
                            self._current_ttfa_ms = int((now - self._last_user_speech_ts) * 1000)
                        self._model_speaking = True
                        self._spoke_in_current_turn = True
                        self._last_local_speech_ts = 0.0
                        if self._awaiting_tool_reply:
                            self._spoke_after_tool = True
                            self._awaiting_tool_reply = False
                        self._cancel_idle_timer()
                        if self._restore_task and not self._restore_task.done():
                            self._restore_task.cancel()
                        if self._music_sleep_task and not self._music_sleep_task.done():
                            self._music_sleep_task.cancel()
                        if self._music.is_playing:
                            await self._on_duck(self._duck_level)
                        if not self._lead_announcing:
                            await self._on_led("speaking")
                    self._voice_play_end = max(now, self._voice_play_end) + len(data) / 48000.0
                    self._model_turn_audio_bytes += len(data)
                    await self._on_voice_pcm(data)

        if sc.output_transcription and sc.output_transcription.text:
            txt = sc.output_transcription.text.strip()
            if txt:
                log.info("[gemini] %s", txt)
                self._model_turn_parts.append(txt)

        if sc.turn_complete:
            self._flush_user_turn()
            self._flush_model_turn()
            self._model_speaking = False
            self._spoke_in_current_turn = False
            if self._pending_tools > 0 or (self._awaiting_tool_reply and not self._spoke_after_tool):
                log.debug("[gemini] turn_complete while waiting for tool reply")
            else:
                remaining = max(0.0, self._voice_play_end - time.monotonic())
                if self._restore_task and not self._restore_task.done():
                    self._restore_task.cancel()
                self._restore_task = self._spawn(self._schedule_restore(remaining + 0.45))

        return True

    async def _receiver(self, session) -> None:
        while self._running:
            got_msg = False
            async for msg in session.receive():
                got_msg = True
                keep_going = await self._process_server_message(session, msg)
                if not keep_going:
                    return
            if not got_msg:
                log.warning("[gemini] receive stream ended (0 messages)")
                return
