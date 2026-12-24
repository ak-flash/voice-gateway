# Графы GigaEdge и порты

Оверлей конфигов — `config/overlay/`, применяется `scripts/apply_overlay.py`.

## Graph A — wake → EOU → ASR
- Основа: `ai-sage/GigaEdge-Models` `offline_assistant/model/config.yaml`.
- Оверлей: `config/overlay/graph_a/offline_assistant.model.yaml` и `core.yaml`.
- `function_calling: config_function_calling_stub.yaml` — LLM/MCP не запускаются.
- `tts: config_tts_stub.yaml` — TTS в этом графе не синтезирует (отдельный graph C).
- Выходы: `user_query_text`, события сессии (`STARTED`, `REPLY` и т.п.) → IPC `query_text`/`session_event`.
- Вход: 50 мс float32 16 кГц (800 сэмплов), подаётся gateway из WS-потока после AEC.
- Отладка выключена: `local_debug_enabled: false`, `debug_dump_prompt: false`.

## Graph B — HA function calling
- Отдельный `Runtime` из `ai-sage/GigaEdge-LLM` `function_calling/model/config.yaml`.
- Входы: `text` (основной), `follow_up`, `cancel`, `dialogue_reset`, `speech_synthesized`, `gender`,
  `pronoun`. Текст подаётся напрямую, не через `debug_text` graph A.
- `ha_catalog.current_room` — русское название комнаты; обновление каталога 60 с.
- MCP: `mcp_http` + `web_transport_curl` + `smart_home_ha`, URL `/api/mcp/assist`, токен из env,
  `NO_PROXY` для HA.
- Выход: `assistant_result`/текст ответа → IPC `assistant_result`.

## Graph C — TTS
- Часть `ai-sage/GigaEdge-Models` `tts/model/config.yaml`: `tts_streaming_audio_output` →
  `tts_audio_accumulator`, VITS ONNX, голоса `voice_1`/`voice_2`.
- Вход: `reply_text`; выход: `SynthesizedAudio` float32 24 кГц чанками, `is_last` завершает фразу.
- Gateway конвертирует float32 → s16le и отправляет в `frameVoice`.

## IPC (gateway ↔ host)
См. `docs/protocols/ipc-v1.md`. Host принимает `audio_chunk` (бинарный float32 800 сэмплов),
`text_request` (graph B), `tts_request` (graph C), `cancel`, `voice_played`, `session_event`.
