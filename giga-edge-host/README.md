# giga-edge-host

C++17-хост локального voice-стека GigaEdge для `voice-gateway`. Общается с Python-шлюзом по
Unix socket через [IPC v1](../docs/protocols/ipc-v1.md): JSON-фреймы (`0x01`) + бинарные PCM (`0x02`).

## Текущий статус
- **IPC-транспорт и stand-in реализованы и проверены** (`src/main.cpp`, тест `server/tests/test_host_bin.py`):
  handshake/version, `audio_start`/`audio_chunk`/`audio_stop`, `text_request` → `assistant_result`,
  `tts_request` → `tts_start`/`tts_audio`+binary/`tts_end`, `cancel`, `voice_played`, ошибки.
- **Stand-in режим** (сборка без SDK) имитирует графы:
  - graph A: после ~0.5 с ненулевого аудио отдаёт `session_event STARTED`, `query_text "пауза"`, `session_event REPLY`;
  - graph B: `text_request` → ответ `Готово: <text>` (`tool_called=true`), для фраз с «неизвестн»/`unknown` —
    `unknown_function=true`, `tool_called=false`;
  - graph C: `tts_request` → 4 чанка float32 24 кГц по 1600 сэмплов + `tts_end`.
- **Интеграция с реальным GigaEdge SDK** (графы A/B/C, модели, GigaEdge-LLM, MCP HA) ещё не подключена:
  требуется сборка SDK на `.30` по [docs/gigaedge-build.md](../docs/gigaedge-build.md).

## Сборка
```bash
# Без SDK (stand-in, проверяется локально/в CI):
g++ -std=c++17 -O2 -Wall -Wextra -Wpedantic -o build/giga-edge-host giga-edge-host/src/main.cpp
# или
cmake -S giga-edge-host -B build/host -DCMAKE_BUILD_TYPE=Release && cmake --build build/host -j

# Запуск:
./build/giga-edge-host --socket /run/voice-gateway/gigaedge.sock
```
Docker-образ (stand-in) — `giga-edge-host/Dockerfile`, подключается сервисом `giga-edge-host` в
корневом `docker-compose.yml`.

## Реальный SDK (план подключения)
1. Собрать SDK pinned commit `2b6ffad3c4f07be7a1447f267c1e12009698c6eb` пресетом `offline_assistant`
   (см. `docs/gigaedge-build.md`), скачать модели `ai-sage/GigaEdge-Models` и `ai-sage/GigaEdge-LLM`,
   применить оверлей `python scripts/apply_overlay.py --models models`.
2. В `giga-edge-host` добавить движок на основе `example/offline_assistant/main.cpp` из SDK:
   - загрузка `model/meta.json`/частей и `EnsureNodesRegistered`;
   - graph A `offline_assistant` с `config_function_calling_stub.yaml`: подавать 800 float32/тик,
     забирать `user_query_text` и события сессии;
   - graph B отдельный `Runtime` `function_calling`: `text_request` подавать во вход `text`
     (не `debug_text`), возвращать `assistant_result`;
   - graph C `tts`: `tts_request` → `SynthesizedAudio` (float32 24 кГц, `is_last`) → `tts_audio`+binary;
   - MCP HTTP `/api/mcp/assist`, `GIGA_EDGE_HA_TOKEN`, `smart_home_ha`, `current_room`.
3. Флаги оверлея `local_debug_enabled: false`, `debug_dump_prompt: false` обязательны; тексты фраз
   и промптов не логировать, сырое аудио не писать.
4. IPC-транспорт (`main.cpp`) при этом остаётся тем же; меняется только реализация обработчиков
   `audio_chunk`/`text_request`/`tts_request`.

## Ограничения stand-in
- Синхронная генерация TTS; `cancel` во время уже начатого синтеза проверяется только на границах
  запросов (в реальном движке нужен асинхронный цикл/поток синтеза).
- Нет загрузки моделей/сети; `/ready` gateway в режиме `ipc` отражает только факт подключения к сокету.
