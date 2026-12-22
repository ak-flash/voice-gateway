import asyncio
import json
import math
import subprocess
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from aiohttp.test_utils import AioHTTPTestCase
from google.genai import types
import server
from aec import EchoCanceller
from chime import alarm_chime_pcm, confirm_chime_pcm, sleep_chime_pcm, wake_chime_pcm
from config import load_settings
from gemini_live import GeminiLiveSession, build_tools, extract_usage_cost
from music import YandexMusicPlayer, resolve_ru_radio
from session_logger import SessionLogger
from timers import TimerManager
from wakeword import WakeWordDetector, could_be_local_command_prefix, normalize_wake_text, parse_local_command


class TestSpeakerServer(AioHTTPTestCase):
    async def get_application(self):
        with patch.dict(
            "os.environ",
            {"GEMINI_API_KEY": "test-dummy-key", "YANDEX_MUSIC_TOKEN": "", "SESSION_LOG_DIR": "", "TIMERS_FILE": "", "TAKT_BRIDGE_ENV": ""},
        ):
            return server.create_app()

    async def test_health_idle_and_takt_webhook(self):
        resp = await self.client.get("/health")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["mode"], "idle")
        self.assertIn("mic_hw_muted", data)
        self.assertFalse(data["gemini_connected"])
        self.assertEqual(data["gemini_model"], "gemini-4-live")
        self.assertTrue(data["aec_enabled"])
        self.assertEqual(data["aec_delay_ms"], 40)
        self.assertFalse(data["has_resumption_handle"])
        self.assertFalse(data["music_configured"])
        self.assertIsNone(data["radio_station"])
        self.assertEqual(data["active_timers"], [])
        self.assertFalse(data["takt_site_bridge"])
        self.assertEqual(data["aec_output_gain"], 12.0)
        self.assertEqual(data["aec_music_output_gain"], 11.0)
        self.assertEqual(data["music_idle_timeout_sec"], 10.0)
        self.assertIn("окей гугл", data["wake_words"])
        self.assertIn("привет гугл", data["wake_words"])
        self.assertIsNone(data["session_log_jsonl"])
        self.assertIsNone(data["session_log_md"])

        music_resp = await self.client.post("/test/music", json={"action": "play", "query": "моя волна"})
        self.assertEqual(music_resp.status, 200)
        music_data = await music_resp.json()
        self.assertFalse(music_data["ok"])
        self.assertEqual(music_data["error"], "yandex_music_token_missing")

        lead_resp = await self.client.post(
            "/webhook/takt-lead",
            json={"source": "taktlab.ru", "task": "Telegram-бот", "contact": "@test"},
        )
        self.assertEqual(lead_resp.status, 200)
        lead_data = await lead_resp.json()
        self.assertTrue(lead_data["ok"])

    async def test_music_without_token(self):
        async def noop(_=None):
            pass

        p = YandexMusicPlayer("", noop, noop)
        res = await p.play("Моя волна")
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "yandex_music_token_missing")

    async def test_music_stop_is_fast(self):
        async def noop(_=None):
            pass

        p = YandexMusicPlayer("", noop, noop)
        p._ffmpeg_proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "import time; time.sleep(10)",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        t0 = time.monotonic()
        res = await p.stop()
        elapsed = time.monotonic() - t0
        self.assertTrue(res["ok"])
        self.assertLess(elapsed, 0.5)


class TestWakeWordAndChime(unittest.TestCase):
    def test_chime_pcm(self):
        w = wake_chime_pcm()
        s = sleep_chime_pcm()
        self.assertGreater(len(w), 4000)
        self.assertGreater(len(s), 4000)
        self.assertEqual(len(w) % 2, 0)
        self.assertEqual(len(s) % 2, 0)

    def test_wakeword_silence(self):
        cfg = load_settings()
        det = WakeWordDetector(cfg.vosk_model_dir, cfg.wake_words)
        self.assertGreater(len(det.phrases), 0)
        silence = b"\x00" * 3200
        self.assertIsNone(det.feed(silence))

    def test_wakeword_normalization(self):
        self.assertEqual(normalize_wake_text("О кей Гугл"), "окей гугл")
        self.assertEqual(normalize_wake_text("ок гугл привет"), "окей гугл привет")
        self.assertEqual(normalize_wake_text("привет гугол"), "привет гугл")
        self.assertEqual(normalize_wake_text("хэй гугла"), "хей гугл")

        cfg = load_settings()
        det = WakeWordDetector(cfg.vosk_model_dir, cfg.wake_words)
        self.assertEqual(det._match(normalize_wake_text("в общем о кей гугл срабатывает")), "окей гугл")
        self.assertEqual(det._match(normalize_wake_text("ок гугл включи музыку")), "окей гугл")
        self.assertEqual(det._match(normalize_wake_text("привет гугол как дела")), "привет гугл")
        self.assertEqual(det._match(normalize_wake_text("хэй гугл")), "хей гугл")
        self.assertEqual(det._match(normalize_wake_text("окей губы")), "окей гугл")

        # Split wake-word stitching within 2.2s
        self.assertIsNone(det._match(normalize_wake_text("окей")))
        det._prev_norm = "окей"
        det._prev_ts = time.monotonic()
        stitched = normalize_wake_text(f"{det._prev_norm} {normalize_wake_text('угол')}")
        self.assertEqual(det._match(stitched), "окей гугл")

        # Music-mode short wake fallback: triggers ONLY when music_playing=True
        class _StubRec:
            def __init__(self, text, is_final=True):
                self._text = text
                self._is_final = is_final

            def Reset(self):
                pass

            def AcceptWaveform(self, _):
                return self._is_final

            def Result(self):
                return json.dumps({"text": self._text})

            def PartialResult(self):
                return json.dumps({"partial": self._text})

        det._rec = _StubRec("окей", is_final=True)
        det._cooldown_until = 0.0
        self.assertIsNone(det.feed(b"\x01\x00" * 320, music_playing=False))
        self.assertEqual(det.feed(b"\x01\x00" * 320, music_playing=True), "окей гугл")

        det._rec = _StubRec("гугл", is_final=False)
        det._cooldown_until = 0.0
        self.assertEqual(det.feed(b"\x01\x00" * 320, music_playing=True), "окей гугл")

        det._rec = _StubRec("привет всем", is_final=True)
        det._cooldown_until = 0.0
        self.assertIsNone(det.feed(b"\x01\x00" * 320, music_playing=True))


class TestEchoCanceller(unittest.TestCase):
    def test_aec3_reduces_echo(self):
        aec = EchoCanceller(stream_delay_ms=0, use_dual_mic=True, output_gain=1.0)
        # Generate 1.2s of broadband speech-like far-end + attenuated echo on both mics
        rng = np.random.default_rng(42)
        n = 16000 + 3200
        ref = (rng.normal(0, 4000, n)).astype(np.int16)
        mic = (0.35 * ref).astype(np.int16)
        interleaved = np.column_stack([mic, mic, ref]).astype(np.int16)

        chunk_samples = 640  # 40ms
        clean_tail = []
        raw_tail = []
        for i in range(0, n - chunk_samples, chunk_samples):
            block = interleaved[i : i + chunk_samples].tobytes()
            clean_pcm, _ref_pcm, raw_rms, clean_rms = aec.process_3ch_40ms(block)
            self.assertEqual(len(clean_pcm), 1280)
            if i >= 8000:
                raw_tail.append(raw_rms)
                clean_tail.append(clean_rms)

        avg_raw = sum(raw_tail) / len(raw_tail)
        avg_clean = sum(clean_tail) / len(clean_tail)
        erle = 20.0 * math.log10(avg_raw / max(avg_clean, 1.0))
        self.assertGreater(erle, 12.0)


class TestSessionLogger(unittest.TestCase):
    def test_session_logger_writes_jsonl_and_md(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            s1 = SessionLogger(log_dir)
            self.assertIsNotNone(s1.jsonl_path)
            self.assertIsNotNone(s1.md_path)
            self.assertTrue(s1.jsonl_path.name.endswith("_session_01.jsonl"))
            self.assertTrue(s1.md_path.name.endswith("_session_01.md"))

            s1.log_event("server_start", model="gemini-4-live")
            did = s1.start_dialog("wakeword:окей гугл")
            self.assertEqual(did, 1)
            s1.log_user_turn("Привет, как дела?")
            s1.log_model_turn("Отлично!", ttfa_ms=320, audio_sec=1.2)
            s1.end_dialog("end_conversation", silent=False, duration_sec=4.5)
            s1.close()

            lines = [json.loads(line) for line in s1.jsonl_path.read_text(encoding="utf-8").splitlines()]
            events = [row["event"] for row in lines]
            self.assertEqual(events, ["server_start", "dialog_start", "user_turn", "model_turn", "dialog_end"])
            md_text = s1.md_path.read_text(encoding="utf-8")
            self.assertIn("## Диалог #1", md_text)
            self.assertIn("**Павел:** Привет, как дела?", md_text)
            self.assertIn("**Gemini", md_text)

            s2 = SessionLogger(log_dir)
            self.assertTrue(s2.jsonl_path.name.endswith("_session_02.jsonl"))
            s2.close()


class _FakeMusic:
    is_playing = False


def _make_server_msg(input_text=None, output_text=None, pcm=None, turn_complete=False, resumption_handle=None):
    parts = [SimpleNamespace(inline_data=SimpleNamespace(data=pcm))] if pcm else []
    sc = SimpleNamespace(
        interrupted=False,
        input_transcription=SimpleNamespace(text=input_text) if input_text else None,
        output_transcription=SimpleNamespace(text=output_text) if output_text else None,
        model_turn=SimpleNamespace(parts=parts) if parts else None,
        turn_complete=turn_complete,
    )
    res_upd = SimpleNamespace(new_handle=resumption_handle) if resumption_handle else None
    return SimpleNamespace(go_away=None, tool_call=None, server_content=sc, session_resumption_update=res_upd)


class TestGeminiMultiTurnAndFullDuplex(unittest.IsolatedAsyncioTestCase):
    async def test_gemini_receiver_survives_multiple_turns(self):
        async def noop(*_args, **_kwargs):
            pass

        with tempfile.TemporaryDirectory() as tmp:
            slog = SessionLogger(Path(tmp))
            slog.start_dialog("test")
            sess_obj = GeminiLiveSession(
                api_key="test-dummy-key",
                model="gemini-4-live",
                voice="Leda",
                duck_level=0.04,
                on_voice_pcm=noop,
                on_clear_voice=noop,
                on_led=noop,
                on_duck=noop,
                on_volume=noop,
                music_player=_FakeMusic(),
                idle_timeout_sec=0.0,
                session_logger=slog,
            )
            sess_obj._running = True

            turns = [
                [
                    _make_server_msg(input_text="Первый вопрос"),
                    _make_server_msg(output_text="Первый ответ", pcm=b"\x01\x00" * 480, turn_complete=True),
                ],
                [
                    _make_server_msg(input_text="Второй вопрос"),
                    _make_server_msg(output_text="Второй ответ", pcm=b"\x02\x00" * 480, turn_complete=True),
                ],
                [],
            ]

            class FakeAsyncSession:
                def __init__(self):
                    self.idx = 0

                async def receive(self):
                    batch = turns[self.idx] if self.idx < len(turns) else []
                    self.idx += 1
                    for item in batch:
                        yield item

            fake = FakeAsyncSession()
            await sess_obj._receiver(fake)
            await sess_obj.stop()
            slog.close()

            self.assertEqual(fake.idx, 3)
            events = [json.loads(line) for line in slog.jsonl_path.read_text(encoding="utf-8").splitlines()]
            user_turns = [e["data"]["text"] for e in events if e["event"] == "user_turn"]
            model_turns = [e["data"]["text"] for e in events if e["event"] == "model_turn"]
            self.assertEqual(user_turns, ["Первый вопрос", "Второй вопрос"])
            self.assertEqual(model_turns, ["Первый ответ", "Второй ответ"])

    async def test_full_duplex_continuous_stream_and_session_resumption(self):
        async def noop(*_args, **_kwargs):
            pass

        sess = GeminiLiveSession(
            api_key="test-dummy-key",
            model="gemini-4-live",
            voice="Leda",
            duck_level=0.04,
            on_voice_pcm=noop,
            on_clear_voice=noop,
            on_led=noop,
            on_duck=noop,
            on_volume=noop,
            music_player=_FakeMusic(),
        )
        sess._running = True
        sess._mic_mute_until = 0.0
        sess._model_speaking = True

        # Continuous stream even while model speaks (AEC3 handles echo)
        sess.push_mic_audio(b"\x05\x00" * 640)
        self.assertEqual(sess._mic_queue.qsize(), 1)

        # Resumption handle saved from server message
        await sess._process_server_message(
            None, _make_server_msg(resumption_handle="handle-xyz-123")
        )
        self.assertTrue(sess.has_resumption_handle)
        cfg = sess._build_config()
        self.assertEqual(cfg.session_resumption.handle, "handle-xyz-123")
        await sess.stop()

    async def test_music_tool_uses_silent_on_ok_and_when_idle_on_error(self):
        scheds = []

        async def noop(*_args, **_kwargs):
            pass

        class StubMusic:
            is_playing = True

            async def play(self, query):
                if query == "fail":
                    return {"ok": False, "error": "not_found"}
                return {"ok": True, "track": "OK"}

        class DummySession:
            async def send_tool_response(self, function_responses):
                scheds.append(function_responses[0].scheduling)

        sess = GeminiLiveSession(
            api_key="test-dummy-key",
            model="gemini-4-live",
            voice="Leda",
            duck_level=0.04,
            on_voice_pcm=noop,
            on_clear_voice=noop,
            on_led=noop,
            on_duck=noop,
            on_volume=noop,
            music_player=StubMusic(),
        )
        sess._running = True
        dummy = DummySession()
        sess._session = dummy

        # When model already spoke before tool -> SILENT; when it hasn't spoken -> WHEN_IDLE; on error -> WHEN_IDLE
        sess._spoke_in_current_turn = True
        await sess._handle_tool_call(dummy, SimpleNamespace(id="1", name="play_music", args={"query": "моя волна"}))
        sess._spoke_in_current_turn = False
        await sess._handle_tool_call(dummy, SimpleNamespace(id="2", name="set_volume", args={"delta": 10}))
        sess._spoke_in_current_turn = True
        await sess._handle_tool_call(dummy, SimpleNamespace(id="3", name="play_music", args={"query": "fail"}))
        sess._spoke_in_current_turn = True
        await sess._handle_tool_call(dummy, SimpleNamespace(id="4", name="end_conversation", args={}))
        self.assertEqual(
            scheds,
            [
                types.FunctionResponseScheduling.SILENT,
                types.FunctionResponseScheduling.WHEN_IDLE,
                types.FunctionResponseScheduling.WHEN_IDLE,
                types.FunctionResponseScheduling.SILENT,
            ],
        )
        await sess.stop()

    async def test_end_conversation_stops_music_on_vyklyuchis(self):
        stopped = []

        async def noop(*_args, **_kwargs):
            pass

        class PlayingMusic:
            is_playing = True

            async def stop(self):
                stopped.append(True)
                self.is_playing = False
                return {"ok": True, "state": "stopped"}

        class DummySession:
            async def send_tool_response(self, **_kwargs):
                pass

        sess = GeminiLiveSession(
            api_key="test-dummy-key",
            model="gemini-4-live",
            voice="Leda",
            duck_level=0.04,
            on_voice_pcm=noop,
            on_clear_voice=noop,
            on_led=noop,
            on_duck=noop,
            on_volume=noop,
            music_player=PlayingMusic(),
        )
        sess._running = True
        dummy = DummySession()
        sess._session = dummy
        sess._last_user_text = "Выключись."

        await sess._handle_tool_call(dummy, SimpleNamespace(id="3", name="end_conversation", args={}))
        self.assertEqual(stopped, [True])
        await sess.stop()

    async def test_session_logger_3wav_and_privacy_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            slog = SessionLogger(root / "logs", audio_dir=root / "audio")
            slog.start_dialog("wakeword:окей гугл")
            slog.log_wake("просто разговор в комнате", "просто разговор в комнате", None)
            slog.log_wake("по музыке вроде теперь все нормально отрабатывает", "по музыке вроде", None)
            slog.log_wake("о кей гугл", "окей гугл", None)
            slog.write_mic_pcm(b"\x01\x00" * 1600)
            slog.write_model_pcm(b"\x02\x00" * 2400)
            slog.write_ref_pcm(b"\x03\x00" * 1600)
            slog.end_dialog("end_conversation", silent=False, duration_sec=2.5)
            slog.close()

            mic_wav = slog.session_audio_dir / "dialog_01_mic.wav"
            gem_wav = slog.session_audio_dir / "dialog_01_gemini.wav"
            ref_wav = slog.session_audio_dir / "dialog_01_ref.wav"
            self.assertTrue(mic_wav.is_file())
            self.assertTrue(gem_wav.is_file())
            self.assertTrue(ref_wav.is_file())
            with wave.open(str(ref_wav), "rb") as w:
                self.assertEqual(w.getframerate(), 16000)
                self.assertEqual(w.getnframes(), 1600)

            jsonl_text = slog.jsonl_path.read_text(encoding="utf-8")
            md_text = slog.md_path.read_text(encoding="utf-8")
            self.assertNotIn("просто разговор в комнате", jsonl_text)
            self.assertNotIn("просто разговор в комнате", md_text)
            self.assertIn("близкий промах", md_text)


class TestLocalCommandsAndCost(unittest.TestCase):
    def test_confirm_chime_and_aec_gain_override(self):
        c = confirm_chime_pcm()
        self.assertGreater(len(c), 2000)
        self.assertEqual(len(c) % 2, 0)

        aec = EchoCanceller(stream_delay_ms=0, use_dual_mic=True, output_gain=8.0)
        rng = np.random.default_rng(7)
        n = 640
        mic = rng.integers(-200, 200, n, dtype=np.int16)
        ref = np.zeros(n, dtype=np.int16)
        block = np.column_stack([mic, mic, ref]).astype(np.int16).tobytes()
        clean_def, _, _, _ = aec.process_3ch_40ms(block)
        clean_low, _, _, _ = aec.process_3ch_40ms(block, gain_override=2.0)
        rms_def = float(np.sqrt(np.mean(np.frombuffer(clean_def, dtype=np.int16).astype(np.float64) ** 2)))
        rms_low = float(np.sqrt(np.mean(np.frombuffer(clean_low, dtype=np.int16).astype(np.float64) ** 2)))
        self.assertGreater(rms_def, rms_low * 1.5)

    def test_parse_local_commands_and_prefixes(self):
        self.assertEqual(
            parse_local_command("тише", is_final=False, music_playing=False),
            {"action": "volume", "delta": -10},
        )
        self.assertEqual(
            parse_local_command("окей гугл сделай погромче", is_final=False, music_playing=True),
            {"action": "volume", "delta": 10},
        )
        self.assertEqual(
            parse_local_command("громкость двадцать пять", is_final=True, music_playing=True),
            {"action": "volume", "percent": 25},
        )
        self.assertEqual(
            parse_local_command("пауза", is_final=False, music_playing=True),
            {"action": "music", "cmd": "pause"},
        )
        self.assertEqual(
            parse_local_command("следующий трек", is_final=False, music_playing=True),
            {"action": "music", "cmd": "next"},
        )
        self.assertEqual(
            parse_local_command("поставь лайк", is_final=False, music_playing=True),
            {"action": "music", "cmd": "like"},
        )
        self.assertIsNone(parse_local_command("хватит", is_final=False, music_playing=False))
        self.assertEqual(
            parse_local_command("хватит", is_final=False, music_playing=True),
            {"action": "music", "cmd": "stop"},
        )
        # Final-only play wave: partial must NOT truncate "включи музыку сплин"
        self.assertIsNone(parse_local_command("включи музыку", is_final=False, music_playing=False))
        self.assertEqual(
            parse_local_command("включи музыку", is_final=True, music_playing=False),
            {"action": "music", "cmd": "play", "query": "моя волна"},
        )
        self.assertIsNone(parse_local_command("включи музыку сплин", is_final=True, music_playing=False))
        self.assertIsNone(parse_local_command("расскажи про марс и его почву сегодня", is_final=True, music_playing=False))

        self.assertTrue(could_be_local_command_prefix("сделай"))
        self.assertFalse(could_be_local_command_prefix("расскажи про марс"))

    def test_extract_usage_cost_and_logger(self):
        um = SimpleNamespace(
            prompt_token_count=1000,
            response_token_count=500,
            total_token_count=1500,
            prompt_tokens_details=[SimpleNamespace(modality="AUDIO", token_count=1000)],
            response_tokens_details=[SimpleNamespace(modality="AUDIO", token_count=500)],
        )
        u = extract_usage_cost(um, rub_rate=100.0)
        self.assertIsNotNone(u)
        self.assertEqual(u["total_tokens"], 1500)
        # 1000 * 3/1e6 + 500 * 12/1e6 = 0.003 + 0.006 = 0.009 USD = 0.90 RUB
        self.assertAlmostEqual(u["usd"], 0.009, places=6)
        self.assertAlmostEqual(u["rub"], 0.9, places=4)

        with tempfile.TemporaryDirectory() as tmp:
            slog = SessionLogger(Path(tmp))
            slog.start_dialog("wakeword:окей гугл")
            slog.log_local_command("тише", {"action": "volume", "delta": -10}, {"ok": True})
            slog.log_usage(u)
            slog.end_dialog("end_conversation", silent=False, duration_sec=3.0, usage_summary=u)
            slog.close()
            md_text = slog.md_path.read_text(encoding="utf-8")
            self.assertIn("Локальная команда (0 ₽)", md_text)
            self.assertIn("Стоимость диалога #1", md_text)


class TestLocalRouterAndKeepalive(AioHTTPTestCase):
    async def get_application(self):
        with patch.dict(
            "os.environ",
            {
                "GEMINI_API_KEY": "test-dummy-key",
                "YANDEX_MUSIC_TOKEN": "",
                "SESSION_LOG_DIR": "",
                "TIMERS_FILE": "",
                "TAKT_BRIDGE_ENV": "",
                "WS_KEEPALIVE_SEC": "1.0",
            },
        ):
            app = server.create_app()
            app[server.BRIDGE_KEY].settings.ws_keepalive_sec = 0.05
            return app

    async def test_local_command_skips_gemini_and_escalation_passes_prebuf(self):
        bridge = self.app[server.BRIDGE_KEY]
        sent_ctrl = []
        gemini_starts = []

        async def fake_send_json(payload):
            sent_ctrl.append(payload)

        async def fake_send_voice(_pcm):
            pass

        bridge.send_json = fake_send_json
        bridge.send_voice_pcm = fake_send_voice
        bridge.gemini.start = lambda initial_pcm=None: gemini_starts.append(initial_pcm)

        await bridge._start_local_listen("окей гугл")
        self.assertTrue(bridge._local_listening)
        await bridge._execute_local_command({"action": "volume", "delta": -10}, "тише")
        self.assertFalse(bridge._local_listening)
        self.assertEqual(bridge._local_cmds_count, 1)
        self.assertEqual(len(gemini_starts), 0)
        self.assertTrue(any(m.get("type") == "volume" and m.get("delta") == -10 for m in sent_ctrl))

        await bridge._start_local_listen("окей гугл")
        bridge._local_prebuf.append(b"\x01\x00" * 640)
        await bridge._escalate_local_to_gemini()
        self.assertTrue(bridge.is_active)
        self.assertEqual(len(gemini_starts), 1)
        self.assertEqual(len(gemini_starts[0]), 1)
        await bridge.deactivate_dialog(silent=True, reason="test")

    async def test_ws_keepalive_sends_ping(self):
        async with self.client.ws_connect("/ws") as ws:
            got_ping = False
            for _ in range(5):
                msg = await asyncio.wait_for(ws.receive(), timeout=1.0)
                if msg.type == server.WSMsgType.TEXT:
                    data = json.loads(msg.data)
                    if data.get("type") == "ping":
                        got_ping = True
                        break
            self.assertTrue(got_ping)


class TestTimersRadioAndSearch(unittest.IsolatedAsyncioTestCase):
    async def test_alarm_chime_and_timer_manager_lifecycle(self):
        a = alarm_chime_pcm()
        self.assertGreater(len(a), 24000)
        self.assertEqual(len(a) % 2, 0)

        fired = []

        async def on_fire(entry):
            fired.append(entry)

        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "timers.json"
            tm = TimerManager(on_fire=on_fire, storage_path=store)
            tm.start()
            res_alarm = tm.set_alarm(23, 59, "Ночь", music_query="моя волна")
            self.assertTrue(res_alarm["ok"])
            self.assertEqual(res_alarm["music_query"], "моя волна")
            self.assertEqual(tm.list_timers()["count"], 1)

            # Reload persistence check
            tm_reloaded = TimerManager(on_fire=on_fire, storage_path=store)
            self.assertEqual(tm_reloaded.list_timers()["count"], 1)

            res_t = tm.set_timer(1, "Кофе")
            self.assertTrue(res_t["ok"])
            self.assertEqual(tm.list_timers()["count"], 2)

            await asyncio.sleep(1.5)
            await tm.stop()
            self.assertEqual(len(fired), 1)
            self.assertEqual(fired[0]["label"], "Кофе")
            cancel_res = tm.cancel_timers("будильник")
            self.assertEqual(cancel_res["cancelled"], 1)
            self.assertEqual(cancel_res["remaining"], 0)

    async def test_ru_radio_resolve_and_next_station(self):
        self.assertEqual(resolve_ru_radio("Европа Плюс")[:2], (0, "Европа Плюс"))
        self.assertEqual(resolve_ru_radio("бизнес фм")[1], "Бизнес FM")
        self.assertEqual(resolve_ru_radio("Наше Радио")[1], "Наше Радио")
        self.assertEqual(resolve_ru_radio("релакс фм")[1], "Релакс FM")
        self.assertIsNone(resolve_ru_radio("несуществующая волна 9999"))

        async def noop(_=None):
            pass

        player = YandexMusicPlayer("", noop, noop)
        played_urls = []

        async def fake_stream(url):
            played_urls.append(url)
            while player._playing:
                await asyncio.sleep(0.05)

        player._stream_url = fake_stream
        r1 = await player.play_radio("Европа Плюс")
        self.assertTrue(r1["ok"])
        self.assertEqual(player.radio_station, "Европа Плюс")
        await asyncio.sleep(0.05)

        r2 = await player.next_track()
        self.assertTrue(r2["ok"])
        self.assertEqual(player.radio_station, "Ретро FM")
        await player.stop()
        self.assertIsNone(player.radio_station)

    async def test_tools_include_google_search_and_new_handlers(self):
        tools = build_tools()
        self.assertTrue(any(getattr(t, "google_search", None) is not None for t in tools))
        decl_names = {
            d.name
            for t in tools
            if getattr(t, "function_declarations", None)
            for d in t.function_declarations
        }
        self.assertTrue(
            {"play_radio", "set_timer", "set_alarm", "manage_timers", "get_current_time"}.issubset(decl_names)
        )

        scheds = []

        async def noop(*_args, **_kwargs):
            pass

        class DummySession:
            async def send_tool_response(self, function_responses):
                scheds.append((function_responses[0].name, function_responses[0].scheduling))

        class StubRadioMusic:
            is_playing = False

            async def play_radio(self, station):
                return {"ok": True, "mode": "radio", "station": station or "Европа Плюс"}

        tm = TimerManager(on_fire=noop)
        sess = GeminiLiveSession(
            api_key="test-dummy-key",
            model="gemini-4-live",
            voice="Leda",
            duck_level=0.04,
            on_voice_pcm=noop,
            on_clear_voice=noop,
            on_led=noop,
            on_duck=noop,
            on_volume=noop,
            music_player=StubRadioMusic(),
            timer_manager=tm,
        )
        sess._running = True
        dummy = DummySession()
        sess._session = dummy

        sess._spoke_in_current_turn = True
        await sess._handle_tool_call(dummy, SimpleNamespace(id="1", name="set_timer", args={"seconds": 15, "label": "чай"}))
        await sess._handle_tool_call(dummy, SimpleNamespace(id="2", name="manage_timers", args={"action": "list"}))
        await sess._handle_tool_call(dummy, SimpleNamespace(id="3", name="get_current_time", args={}))
        await sess._handle_tool_call(dummy, SimpleNamespace(id="4", name="play_radio", args={"station": "Наше Радио"}))
        self.assertEqual(
            scheds,
            [
                ("set_timer", types.FunctionResponseScheduling.SILENT),
                ("manage_timers", types.FunctionResponseScheduling.WHEN_IDLE),
                ("get_current_time", types.FunctionResponseScheduling.WHEN_IDLE),
                ("play_radio", types.FunctionResponseScheduling.SILENT),
            ],
        )
        await sess.stop()


class TestSpeechAwareIdleGuard(unittest.IsolatedAsyncioTestCase):
    async def test_idle_timer_does_not_cut_off_active_user_speech(self):
        ended = []

        async def noop(*_args, **_kwargs):
            pass

        async def on_end(silent, reason):
            ended.append((silent, reason))

        sess = GeminiLiveSession(
            api_key="test-dummy-key",
            model="gemini-4-live",
            voice="Leda",
            duck_level=0.04,
            on_voice_pcm=noop,
            on_clear_voice=noop,
            on_led=noop,
            on_duck=noop,
            on_volume=noop,
            music_player=_FakeMusic(),
            idle_timeout_sec=0.15,
            on_dialog_end=on_end,
        )
        sess._running = True
        sess._mic_mute_until = 0.0
        sess._reset_idle_timer()

        await asyncio.sleep(0.05)
        loud_pcm = (np.ones(640, dtype=np.int16) * 800).tobytes()
        sess.push_mic_audio(loud_pcm)

        await asyncio.sleep(0.20)
        self.assertEqual(ended, [])
        await sess.stop()


class TestAuditSession04PrivacyAndTuning(unittest.TestCase):
    def test_set_alarm_replaces_duplicate_time(self):
        async def noop(*_args, **_kwargs):
            pass

        with tempfile.TemporaryDirectory() as tmp:
            mgr = TimerManager(on_fire=noop, storage_path=Path(tmp) / "timers.json")
            r1 = mgr.set_alarm(8, 0, label="Утро")
            self.assertTrue(r1["ok"])
            self.assertFalse(r1["replaced"])

            r2 = mgr.set_alarm(8, 0, music_query="Моя волна")
            self.assertTrue(r2["ok"])
            self.assertTrue(r2["replaced"])
            self.assertEqual(r2["music_query"], "Моя волна")

            listed = mgr.list_timers()
            self.assertEqual(listed["count"], 1)
            self.assertEqual(listed["timers"][0]["id"], r2["id"])

    def test_takt_lead_prompt_privacy_no_phone_and_topic_first(self):
        from gemini_live import build_takt_lead_prompt

        prompt = build_takt_lead_prompt(
            {
                "source": "/",
                "name": "Алексей",
                "task": "Нужен Telegram-бот с интеграцией amoCRM и приёмом оплат",
                "contact": "+79991112233",
                "note": "Бюджет 80 тысяч, старт в понедельник",
            }
        )
        self.assertNotIn("79991112233", prompt)
        self.assertNotIn("9991112233", prompt)
        self.assertIn("taktlab.ru", prompt)
        self.assertIn("Алексей", prompt)
        self.assertIn("краткую тему", prompt)
        self.assertIn("только если Павел сам переспросит", prompt)

    def test_should_escalate_local_window_extends_during_speech_and_prefix(self):
        from server import should_escalate_local_window

        # Active speech extends past base_window (3.5s) up to max_window (5.5s)
        self.assertFalse(
            should_escalate_local_window(
                elapsed_sec=3.6,
                base_window_sec=3.5,
                max_window_sec=5.5,
                since_last_speech_sec=0.2,
                text="",
                is_final=False,
            )
        )
        # Active local command prefix extends past base_window
        self.assertFalse(
            should_escalate_local_window(
                elapsed_sec=3.6,
                base_window_sec=3.5,
                max_window_sec=5.5,
                since_last_speech_sec=1.5,
                text="сделай",
                is_final=False,
            )
        )
        # Silence past base_window with no prefix -> escalate
        self.assertTrue(
            should_escalate_local_window(
                elapsed_sec=3.6,
                base_window_sec=3.5,
                max_window_sec=5.5,
                since_last_speech_sec=1.5,
                text="",
                is_final=False,
            )
        )
        # Hard cap at max_window -> escalate
        self.assertTrue(
            should_escalate_local_window(
                elapsed_sec=5.6,
                base_window_sec=3.5,
                max_window_sec=5.5,
                since_last_speech_sec=0.1,
                text="сделай",
                is_final=False,
            )
        )
        # Non-local text -> escalate immediately
        self.assertTrue(
            should_escalate_local_window(
                elapsed_sec=1.2,
                base_window_sec=3.5,
                max_window_sec=5.5,
                since_last_speech_sec=0.1,
                text="сколько сейчас время",
                is_final=False,
            )
        )

    def test_wakeword_does_not_log_room_speech_at_info(self):
        import threading
        from wakeword import WakeWordDetector

        class FakeRec:
            def AcceptWaveform(self, _pcm):
                return True

            def Result(self):
                return json.dumps({"text": "личный разговор в комнате"}, ensure_ascii=False)

            def PartialResult(self):
                return json.dumps({"partial": ""})

            def Reset(self):
                pass

        det = object.__new__(WakeWordDetector)
        det._phrases = ["окей гугл"]
        det._cooldown_sec = 2.0
        det._on_heard = None
        det._lock = threading.Lock()
        det._cooldown_until = 0.0
        det._prev_norm = ""
        det._prev_ts = 0.0
        det._rec = FakeRec()

        with self.assertNoLogs("wakeword", level="INFO"):
            hit = det.feed(b"\x01\x00" * 640)
        self.assertIsNone(hit)


if __name__ == "__main__":
    unittest.main()
