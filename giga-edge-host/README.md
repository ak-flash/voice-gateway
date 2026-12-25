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
- **Движок на реальном GigaEdge SDK реализован и проверён на `.30`** (`src/engine.h`,
  `src/sdk_engine.cpp`): загрузка `meta.json`/частей, `RuntimeManager` для graph A/B/C, MCP HTTP `ha`,
  personalization, TTS `SynthesizedAudio` (по умолчанию `voice_2`). Включается сборкой с
  `-DGIGAEDGE_USE_SDK=ON` и запуском с `--sdk --models <dir>`; без SDK/`--models`/`--standin` работает
  stand-in. Проверены `text_request` → `assistant_result` (virtual_house, свет `on_off` меняется),
  `tts_request` → `tts_start`/`tts_audio`+binary/`tts_end`, 50-мс аудио → события сессии, загрузка
  реальных spotter/asr/eou/LLM/TTS. Подробно — [docs/gigaedge-build.md](../docs/gigaedge-build.md),
  `docs/asr-benchmark.md`, `docs/perf.md`, `docs/acceptance.md`.

## Сборка
```bash
# Без SDK (stand-in, проверяется локально/в CI):
g++ -std=c++17 -O2 -Wall -Wextra -Wpedantic -o build/giga-edge-host giga-edge-host/src/main.cpp
# или
cmake -S giga-edge-host -B build/host -DCMAKE_BUILD_TYPE=Release && cmake --build build/host -j

# Запуск:
./build/giga-edge-host --socket /run/voice-gateway/gigaedge.sock
```
Docker-образ с реальным SDK — `giga-edge-host/Dockerfile` (multi-stage), подключается сервисом
`giga-edge-host` в корневом `docker-compose.yml` (`--sdk --models /models`, том `./models:/models:ro`,
`GIGAEDGE_HA_TOKEN`, `--ha-url`). Сборка образа не проверялась: на `.30` нет доступа к Docker daemon;
`docker compose config` валиден.

## Реальный SDK
1. Собрать SDK pinned commit `2b6ffad3c4f07be7a1447f267c1e12009698c6eb` пресетом `offline_assistant`
   (см. `docs/gigaedge-build.md`), скачать модели `ai-sage/GigaEdge-Models` и `ai-sage/GigaEdge-LLM`,
   применить оверлей `python scripts/apply_overlay.py --models models`.
2. Собрать хост с движком:
   ```bash
   cmake -S giga-edge-host -B build/host-sdk -DCMAKE_BUILD_TYPE=Release \
     -DGIGAEDGE_USE_SDK=ON -DGIGAEDGE_SDK_DIR=/path/to/giga-edge-sdk
   cmake --build build/host-sdk -j
   ./build/host-sdk/giga-edge-host --sdk --models /path/to/models \
     --socket /run/voice-gateway/gigaedge.sock
   ```
   `GIGAEDGE_SDK_DIR` обязателен; зависимости из `build_linux_x86_64` подхватываются через
   `GIGAEDGE_DEPS_BUILD` (по умолчанию `<SDK>/build_linux_x86_64`).
3. Движок использует:
   - graph A `offline_assistant` (features `eou`/`asr`/`assistant_debug_text`, `function_calling` — stub):
     800 float32/тик, `user_query_text`, события сессии;
   - graph B отдельный `Runtime` из `function_calling/model/runtime.yaml` (создаёт `apply_overlay.py`):
     вход `text`, выход `assistant_result`, MCP HTTP `/api/mcp/assist`, `GIGA_EDGE_HA_TOKEN`,
     `smart_home_ha`, `current_room`; промежуточные `tool_calls` выставляют `tool_called=true`;
   - graph C отдельный `Runtime` из `tts/model/runtime.yaml`: `SynthesizedAudio` (float32 24 кГц,
     `is_last`) → `tts_audio`+binary + `tts_end`; голос по умолчанию `voice_2` (A/B — `docs/perf.md`).

## Известные ограничения SDK-движка
- Переключение голоса graph C (`voice_1` ↔ `voice_2`) в одном процессе после первого синтеза
  зависает внутри SDK `SetVoice`; gateway использует один голос (`voice_2`). Для смены голоса —
  перезапуск host.
- Аудио graph A обрабатывается в реальном темпе 50-мс тиков; отмена/диалог — через `cancel`/
  `dialogue_reset` в graph B и `cancel_session` в graph A (не тестировалось на живом HA).
- `Main` принимает одного IPC-клиента последовательно (как и gateway — один активный клиент).
- Graph C синтезирует фразы строго по одной: `tts_request` ставится в очередь, следующий текст
  уходит в VITS только после `is_last` предыдущего. Это защищает от потери сегментов при
  стриминге LLM; отмена активной фразы освобождает очередь после её финального чанка.

## Ограничения stand-in
- Синхронная генерация TTS; `cancel` во время уже начатого синтеза проверяется только на границах
  запросов (в реальном движке нужен асинхронный цикл/поток синтеза).
- Нет загрузки моделей/сети; `/ready` gateway в режиме `ipc` отражает только факт подключения к сокету.
