# Приёмка MVP

Статус: выполняется по мере реализации. Дата локального прогона: 2026-12-24.

## Что проверено локально
- `python -m pytest server/tests -q`: **88 passed** (Python 3.13, `.venv`).
  - конфиг/валидация/маскирование секретов; реестр модулей и изоляция ошибок;
  - ребуфер: 50 мс → 800 сэмплов float32, compat 40 мс, переполнение/drop oldest, underrun,
    timestamp/seq gaps, WS v1/legacy-кадры, ошибки длины/версии/тега;
  - intent-router: корпус **41 фраза** (`tests/corpus/phrases.yaml`), музыкальные команды/поиск,
    негативные фразы, каскад промахов (10 unknown + 10 HA-miss), 24 музыкальные фразы;
  - WS gateway: `/health` 200, `/ready`, `/metrics`, `/last` 404 при opt-in off, auth 401,
    lease 409, reconnect с сохранением `session_id`, v1/legacy/40 мс/MIC_REF кадры, битый кадр →
    `error` + close 1002, huge frame (в тесте клиента) → close 1009, музыка, TTS-чанки в `frameVoice`,
    TTS failure → текстовый fallback + `/last`, ducking музыки (`duck`), HA-маршрут, HA miss → каскад general/уточнение,
    general без LLM → отказ, general с LLM (fake) → ответ + SQLite external=1, ASR-инжект → музыка;
  - внешний LLM: fake OpenAI-сервер (успех, retry 500, timeout, stream SSE, circuit breaker, no-key);
  - TTS-пайплайн: float32→s16le/clipping/NaN, ресемплинг 24↔16 кГц, чанки по 4800 байт,
    `is_last`/remainder, пустой текст/чанк, cancel/clear;
  - Яндекс Музыка (fake player): команды, поиск/радио, без токена disabled, auth-ошибка degraded,
    маскирование токена, сообщение «не найдено»;
  - IPC v1: handshake, JSON+binary, bad handshake, oversize/unknown frame, права сокета 0660;
  - C++ `giga-edge-host` (stand-in): компиляция g++, реальный Unix-socket IPC с `GigaEdgeIpcHost`
    (text_request/assistant_result, unknown_function, TTS 4×1600 float32 + binary, audio 1 с →
    `STARTED`/`query_text`/`REPLY`, voice_played, bad handshake, перезапуск host и reconnect);
  - overlay конфигов: deep merge, сохранение ключей/`current_room`, `local_debug_enabled: false`,
    `debug_dump_prompt: false`, stub-графы; журнал SQLite: только метаданные, retention, backup/restore;
  - Vosk baseline: `VoskAsr` (PCM16/WAV/wake filter/WER), `VoskHost` E2E по WS (`GIGAEDGE_HOST_MODE=vosk`),
    валидация `VOSK_MODEL_DIR`/`VOSK_WAKE_WORDS` (fake Vosk).
- Smoke `scripts/ws_test_client.py` на запущенном gateway (mock): stream 50 мс, `--bad-token` → 401,
  `--second-client` → 409, `--huge-frame` → 1009, `--bad-frame` → 1002, `--disconnect-after` →
  reconnect/session_id `s1`, `--text "пауза"` → ответ/TTS.
- Smoke gateway ↔ C++ host (`GIGAEDGE_HOST_MODE=ipc`): `/ready` true, поток 1.5 с →
  `query_text` от host → ответ музыки → `voice_bytes=12800`, reconnect после рестарта host.
- Go-агент: временный Go 1.24.0 (`/tmp/opencode/go`): `gofmt`, `go vet ./...`, `go test ./...` — OK
  (map кнопок, ducking, LED, epoch voice, 50 мс кадры, WS v1); собраны `agent-amd64` и `agent-arm64`
  (`CGO_ENABLED=0`, 8.0/7.6 МБ). Подключение к колонке/поток с `.30` не проверялось.
- Vosk реальная модель `vosk-model-small-ru-0.22` (`vosk==0.3.45`, Python 3.13): загрузка и
  `scripts/vosk_benchmark.py` на 4 синтетических WAV — OK (пустой текст ожидаем; latency 0.24–0.46 с,
  RTF 0.13–0.46, не `.30`); речевые WAV/WER против GigaAM не проверялись.
- `WS_TOKEN=test docker compose config` — exit 0 (валидный Compose); `docker compose up` не запускался.

## Что не проверено (нужны доступы/железо)
- Реальные HA-токен, `/api/mcp/assist` и `tools/list`, exposed Assist-сущности (0.1.2–0.1.3).
- Реальный токен Яндекс Музыки и API (0.1.4).
- Реальный ключ внешнего LLM и ответ через прокси (0.1.6).
- Сборка GigaEdge SDK на `.30`, скачивание/сверка моделей (`meta.json`) и графы A/B/C, WER/латентность/RTF/CPU/RAM/SLO
  (0.2.3, 2.1.1–2.2.9, 3.2.x, 4.1.4–4.1.6).
- Подключение колонки и поток с `.30` (1.1.5), 10-минутный и 24-часовой прогоны (1.2.7, 5.2.1–5.2.3).
- `docker compose up`/сборка образов (docker daemon недоступен на рабочей станции; Compose проверен
  через `docker compose config`, Dockerfile подготовлены; `make host-cmake` требует cmake ≥ 3.16 — на `.30` есть).
- 30/20/10 реальных сценариев HA/музыки/LLM и SLO-замеры (3.2.3, 3.4.4, 5.2.5);
  реальный API Яндекс Музыки и LLM→streaming→TTS (3.4.2) не проверялись.

## Реальные E2E-сценарии (после доступов)
1. Wake word «Гига Ёж» → HA-команда (свет/климат/шторы) → ответ голосом, проверка `voice_played`.
2. Музыка: поиск, пауза, далее, громкость, стоп; ducking на TTS; reconnect колонки.
3. Общий вопрос → внешний LLM → TTS; при отключённом ключе — текстовый отказ, HA/музыка живы.
4. Неизвестная фраза → уточнение; HA `UNKNOWN_FUNCTION` → каскад general (пометка «ушло наружу»).
5. Отказ TTS/host → ответ через текстовый сток без потери сессии.
6. Smoke 24 ч: обрывы сети/HA/LLM/колонки, перезапуск контейнеров, ротация логов, отсутствие
   фраз/промптов/секретов в логах и сырого аудио на диске.
