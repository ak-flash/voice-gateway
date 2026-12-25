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
- Для самостоятельного runtime оверлей `config/overlay/graph_b/function_calling.yaml` пишет
  `function_calling/model/runtime.yaml`: полный runtime root с `num_threads: 2`, окружением
  `mcp` (`protocol_version: 2025-11-25`, resource hydration) и копией узлов/промптов; исходный
  `config.yaml` не меняется (его использует graph A в составе core).
- `nodes_patch` правит `params` узлов по `name` в обоих файлах; `ha_catalog.current_room` —
  русское название комнаты (пустое значение в оверлее не затирает настроенную), обновление
  каталога 60 с.
- Входы: `text` (основной), `follow_up`, `cancel`, `dialogue_reset`, `speech_synthesized`, `gender`,
  `pronoun`. Текст подаётся напрямую, не через `debug_text` graph A.
- MCP: `mcp_http` + `web_transport_curl` + `smart_home_ha`, URL `/api/mcp/assist`, токен из env,
  `NO_PROXY` для HA.
- Выход: `assistant_result`/текст ответа → IPC `assistant_result`; промежуточные результаты с
  `tool_calls` не выдаются клиенту, а выставляют `tool_called=true` в финальном ответе.

## Graph C — TTS
- Часть `ai-sage/GigaEdge-Models` `tts/model/config.yaml`: `tts_streaming_audio_output` →
  `tts_audio_accumulator`, VITS ONNX, голоса `voice_1`/`voice_2`.
- Оверлей `config/overlay/graph_c/tts.yaml` пишет `tts/model/runtime.yaml` с `num_threads: 1`;
  исходный `config.yaml` не меняется. По A/B 10 фраз выбран `voice_2` (default в базовом
  конфиге и персонаже `male`), `threads=2`, `min_lead_ms=400`, 24 кГц.
- Вход: `text`, `voice`; выход: `SynthesizedAudio` float32 24 кГц чанками, `is_last` завершает фразу.
  Host сериализует фразы через очередь (`queue_c_`): новый текст подаётся только после `is_last`,
  поэтому быстрый стриминг сегментов LLM не теряет и не подвешивает синтез.
- Gateway конвертирует float32 → s16le и отправляет в `frameVoice`.

## IPC (gateway ↔ host)
См. `docs/protocols/ipc-v1.md`. Host принимает `audio_chunk` (бинарный float32 800 сэмплов),
`text_request` (graph B), `tts_request` (graph C), `cancel`, `voice_played`, `session_event`.
