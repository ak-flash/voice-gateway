# Зафиксированные решения

Дата: 2026-12-24. Обновляется по ходу реализации; при изменении — новый раздел с датой.

## Архитектура
- **GigaEdge SDK** (commit `2b6ffad3c4f07be7a1447f267c1e12009698c6eb`, MIT) — локальный voice-стек:
  spotter TFLite («Гига Ёж»), GigaAM v4 int8 ONNX ASR, EOU ONNX, VITS TTS, GigaEdge-LLM function calling,
  `smart_home_ha` + `mcp_http`.
- **Граница C++/Python:** Python `voice-gateway` — WS-транспорт, lease, ребуфер/тики 50 мс, AEC,
  intent-router, Яндекс Музыка, внешний LLM, текстовая доставка, health/metrics, ресемплинг TTS.
  C++ `giga-edge-host` — графы GigaEdge, модели и MCP HA. Связь — Unix socket IPC v1
  (JSON + бинарные PCM-кадры).
- **Графы:**
  - A — `offline_assistant` + `config_function_calling_stub.yaml` (только wake/EOU/ASR → `user_query_text`),
    без LLM/MCP/TTS;
  - B — отдельный `Runtime` из конфига `function_calling`: вход `text` (плюс `follow_up`, `cancel`,
    `dialogue_reset`, `speech_synthesized`, `gender`, `pronoun`), GigaEdge-LLM + MCP HA;
  - C — `tts`: `tts_streaming_audio_output` + `tts_audio_accumulator` (VITS, 24 кГц).
- **GigaEdge-LLM** — только function calling Home Assistant. Музыка, дата, громкость, общие вопросы — вне
  его области (зафиксировано в SDK).
- **Каскад классификации:** rule-based → при неуверенности/`UNKNOWN_FUNCTION`/пустом tool call:
  уточнение либо передача в general с пометкой «ушло наружу» (если внешний LLM включён).
- **50 мс нативно:** агент шлёт 50 мс (800 сэмплов, 1600 байт на канал); gateway подаёт ровно 800 сэмплов
  float32 на тик. Ребуфер 40→50 мс — только compat-режим для старого агента; учитывает дрейф/дроп/вставку.
- **Один активный WS-клиент:** lease; второй клиент получает HTTP 409; reconnect сохраняет состояние
  музыки и сессию в gateway.
- **Конец проигрывания:** агент шлёт `voice_played` по факту опустошения voice-буфера; gateway передаёт
  его в host; `tts_playback_timer` — только страховка.
- **Яндекс Музыка:** обязательный Python-модуль `modules/yandex_music.py`, прямые команды/API мимо LLM;
  без токена — DISABLED/DEGRADED, остальной контур работает.
- **Общие вопросы:** только внешний OpenAI-совместимый LLM; без ключа — понятный текстовый отказ.
- **TTS:** GigaEdge VITS для всех ответов; при ошибке/таймауте — текстовый fallback. Piper исключён из MVP.
  Голос по умолчанию — **`voice_2`** (A/B 10 фраз, default graph C и персонажа `male`; переключение
  голоса в одном процессе SDK зависает — используется один голос на процесс). Graph C синтезирует
  фразы по одной через очередь host: следующий сегмент стриминга LLM подаётся после `is_last`.
- **Vosk:** добавлен как baseline/offline-ASR для сравнения с GigaAM v4 (`GIGAEDGE_HOST_MODE=vosk`,
  `server/providers/asr_vosk.py`, `server/adapters/vosk_host.py`, `scripts/vosk_benchmark.py`);
  в production-контуре MVP основным ASR остаётся GigaAM v4 в `giga-edge-host`. Модель
  `vosk-model-small-ru-0.22` в `models/` (не коммитится).
- **Текстовая доставка:** `/last` (opt-in), лог info без текста фраз, HA event/notify по конфигу; при
  недоступном TTS ответ не теряется.
- **HA:** ≥ 2026.9, MCP `/api/mcp/assist`, exposed Assist-сущности — первичный allowlist; опасные домены
  (lock/alarm/garage) требуют подтверждения в gateway. REST — резерв.
- **AEC:** базово `server/aec.py` (WebRTC AEC3, 3ch mic+ref, output_gain); GigaEdge Enhance — кандидат на
  замену после замера ERLE/CPU/задержки. На синтетике ERLE **37–40 дБ**, но near-end речь
  ослабляется на 10–16 дБ: при near-end 0.6×TTS wake/ASR уже нестабильны. Поэтому усиление AEC и
  порог near-end проверяются на реальной колонке/микрофоне (2.2.6), `aec_output_gain=12` — на клиппинг.
- **Оверлей конфигов:** `config/overlay/*` применяется `scripts/apply_overlay.py` после `hf download`;
  скачанные конфиги не правятся вручную. `local_debug_enabled: false`, `debug_dump_prompt: false` во всех
  оверлеях.
- **Модели:** `models.lock` (ревизии HF, размеры, LFS sha256); веса в git не коммитятся.
- **Хранение:** SQLite + JSONL метаданные; сырое аудио по умолчанию не пишется; транскрипты — opt-in.
- **Колонка:** Xiaomi Mi Smart Speaker AS09A/L09G (root/SSH), изменения только в `/data/ai-speaker/`,
  системные скрипты/watchdog не трогать.

## Вне MVP
Диктовка, заметки, таймеры, сохранение транскриптов, админка, локальная LLM для общих вопросов,
альтернативные TTS (Piper/Silero), кнопки/LED колонки, GigaEdge Enhance.

## Открытые пункты (требуют доступов/железа)
- Токен HA и проверка `/api/mcp/assist` tools/list на реальном HA (этап 0.1.2–0.1.3).
- Токен Яндекс Музыки и проверка API (0.1.4).
- Ключ внешнего LLM и проверка через прокси (0.1.6).
- Сборка GigaEdge SDK на `.30` (2.1.1) и замеры SLO (этап 2).
- Согласование лицензии моделей голоса TTS с правообладателем до production (см. `docs/gigaedge-licenses.md`).

## Реализация каркаса (2026-12-24)
- Python `voice-gateway`: `server/app.py` + `core/` (config/logging/registry/storage/types/contracts),
  `pipeline/` (frames/rebuffer/aec), `adapters/` (ws в `app.py`, `ipc.py`, `ipc_host.py`, `mock_host.py`,
  `text_sink.py`), `modules/intent.py`, `modules/yandex_music.py`, `providers/llm.py`, `providers/tts.py`.
- `giga-edge-host`: реализован C++17 IPC v1 сервер (`src/main.cpp`, CMake, Dockerfile) в stand-in режиме;
  IPC-транспорт проверен тестом с Python gateway. Реальная интеграция GigaEdge SDK (графы A/B/C, модели,
  GigaEdge-LLM, MCP HA) ожидает сборки SDK на `.30` (см. `giga-edge-host/README.md`).
- Текстовый сток: `/last` opt-in; HA notify по конфигу (`HA_NOTIFY_ENABLED`, `HA_URL`, `HA_TOKEN`);
  лог info без фраз; `TextSink` покрыт тестами, включая fake HA notify.
- Агент: кадры 50 мс, WS v1 заголовок, `voice_played` по опустошению буфера (с запасом 200 мс),
  heartbeat 10 с, reconnect backoff 2→15 с, кнопки/LED по умолчанию выключены (`--buttons`, `--led`).
  Go-агент проверен временным Go 1.24.0: `gofmt`, `go vet`, `go test` — OK; собраны amd64 и arm64.
- Ducking музыки: gateway шлёт `duck` (`duck_level`, default 0.04) перед TTS и `target=1.0` по
  `voice_played`/ошибке TTS; агент применяет плавный ramp 180 мс.
- Тесты: 79 pytest (включая компиляцию и IPC-тест C++ host через g++), 41 фраза корпуса;
  CI `.github/workflows/ci.yml` (pytest + отдельный job сборки host).
- Docker: multi-stage образы `gateway` (691 МБ) и `giga-edge-host` (143 МБ) собраны на `.30`;
  полный Compose-стек с `models/` ro и `virtual_house` проверен (IPC, HA MCP, TTS, health/debug).
  Основной путь — `docker compose`; `docker-compose.prebuilt.yml` — для Dockge/Portainer/другого
  хоста, оркестратор не обязателен.
- Оверлей сохраняет ранее заполненный `current_room` при повторном применении (тест).
- Vosk baseline: провайдер/хост/CLI/конфиг (`GIGAEDGE_HOST_MODE=vosk`, `VOSK_MODEL_DIR`,
  `VOSK_WAKE_WORDS`), 9 тестов (fake Vosk, включая E2E WS и WER); реальная модель
  `vosk-model-small-ru-0.22` проверена smoke-прогоном на 4 тестовых WAV (загрузка/транскрипция без
  ошибок, речи в файлах нет). WER-замер на речевом корпусе и сравнение с GigaAM v4 — после записи
  корпуса и сборки host (задача 2.2.4).


## Итог MVP (локальная часть, 2026-12-24)

Реализовано и проверено локально (134 pytest на 2026-12-25 + Go-тесты агента + 10-минутный soak):
- **Транспорт/агент:** WS v1 (50 мс, 800 сэмплов), lease одного клиента, reconnect с сохранением
  сессии/музыки, ребуфер с допуском timestamp-джиттера, AEC3-адаптер (livekit), Go-агент amd64/arm64.
- **Host IPC v1:** Unix socket, handshake/version, 50-мс аудио, text/TTS/cancel/voice_played,
  события сессии `STARTED`/`REPLY`, `query_text`; C++ stand-in host собирается g++/CMake и покрыт
  интеграционными тестами (поток, отмена, restart/reconnect, ошибки моделей, handshake timeout).
- **Маршрутизация:** правила + каскад HA-miss/UNKNOWN (уточнение или general с пометкой «ушло наружу»),
  Яндекс Музыка отдельным модулем мимо LLM, HA через graph B `text_request`/`assistant_result`,
  подтверждение опасных доменов lock/alarm/garage.
- **Внешний LLM:** OpenAI-совместимый провайдер (chat + stream, retries, circuit breaker, SQLite
  метаданных), TLS/SSRF-валидация `base_url`/DNS, запрет redirects, стриминг → сегментатор → ранний TTS.
- **TTS/текстовый сток:** VITS-пайплайн 24→16 кГц/s16le, чанки 100 мс, ducking музыки, `voice_played`
  + таймер-страховка, таймауты/ошибки TTS → cancel + текстовый fallback (`/last` opt-in, HA notify опц.).
- **Read-only отладка:** `/debug` (JSON) и `/debug/ui` на health-порту — состояние компонент, host/WS,
  счётчики, ребуфер/AEC/TTS, алерты, маскированный конфиг; без мутаций, форм и текстов фраз.
  Редактирование конфига/секретов из UI остаётся вне MVP.
- **Надёжность/наблюдаемость:** `/health`, `/ready`, `/metrics`, SQLite retention/backup, мониторинг
  компонентов host/HA/музыка/LLM с алертами в лог/webhook; оверлей с выключенной отладкой;
  mock HA (`scripts/mock_ha.py`), mock LLM (`scripts/mock_llm.py`), сценарии LLM 10/10/10, soak.
- **Vosk baseline:** реальная модель `vosk-model-small-ru-0.22` для офлайн-тестов/сравнения; production
  ASR — GigaAM v4 после сборки SDK.

Остаются внешние блокеры (не код): токены/доступы HA 2026.9, Яндекс Музыки, внешнего LLM, SSH/сеть
`.30`; скачивание и сверка моделей HF; сборка реального GigaEdge SDK и проверка графов A/B/C,
EOU/`reply_played`/`suppress_wake_on_reply`, реальные замеры SLO/WER/RTF и 24-часовой smoke.

Опции после MVP (не входят в MVP): диктовка/заметки/таймеры, сохранение транскриптов, админка,
локальная LLM для общих вопросов, альтернативные TTS (Piper/Silero), кнопки/LED, GigaEdge Enhance.
