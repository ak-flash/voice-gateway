# Приёмка MVP

Статус: выполняется по мере реализации. Дата локального прогона: 2026-12-24; дополнено 2026-12-25
(проверки на `.30`, модели HF, агент, SDK).

## Что проверено локально
- **Сеть `.30` (0.1.5)** — 2026-12-25, непосредственно на `192.168.1.30`: `.33:8123` → 200;
  `.30:8765` занят сторонним сервисом AI Панель (pm2-root); `.30:8080` свободен; `.30:8888` (gost)
  отвечает 407 без логина/пароля; Tailscale Running/TUN, пиры видны; `ufw` выключен (`ENABLED=no`),
  iptables/nft без root не читаются. Подробно — `docs/network-check.md`. В Compose добавлены
  `WS_PUBLISH_PORT`/`HEALTH_PUBLISH_PORT`.
- **Модели HF (0.2.3)** — 2026-12-25: скачаны `GigaEdge-Models` и `GigaEdge-LLM` во `/tmp/opencode/hf-models`;
  `scripts/verify_models.py` → `files ok=88 bad=0 missing=0`, `meta parts ok=11 bad=0`; в `models.lock`
  добавлены `lib_version` (8 конфигов); оверлей применён, вложенные debug-флаги выключены. Подробно —
  `docs/models-verify.md`.
- **Агент (1.1.5)** — 2026-12-25: собраны статические `agent-amd64` (5.4 МБ) и `agent-arm64` (5.1 МБ,
  ELF aarch64); `go test ./...` OK. Подключение с синтетическим источником (`--test-source --test-frames 40`)
  к локальному gateway на `127.0.0.1:18765` (порт 8765 на `.30` занят): `hello`, 40 кадров по 50 мс
  (2 с), gateway принял поток и закрыл соединение без ошибок. Буквальный `ws://192.168.1.30:8765/ws`
  не использовался из-за конфликта порта (см. `docs/network-check.md`).
- `python -m pytest server/tests -q`: **131 passed** (Python 3.13, `.venv`, 2026-12-24).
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
    TLS/SSRF-валидация `base_url` (https по умолчанию, запрет credentials/private/loopback/link-local,
    DNS-резолв, запрет redirects, dev-флаг `LLM_ALLOW_INSECURE_HTTP` только для localhost/тестов);
  - стриминг `general_query` → `stream_chat` → сегментатор предложений → ранний TTS по сегментам
    (`llm_stream_requests_total`, 2 TTS-запроса), fallback без ключа/при ошибке;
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
  - опасные домены lock/alarm/garage: подтверждение «да»/отмена «нет», без подтверждения HA не вызывается;
  - опасные домены и fallback при недоступном HA задокументированы в `docs/ha-check.md`;
  - мониторинг: `/health` содержит `alerts` (host/ha/music/llm), переходы ok↔down/degraded и recovery,
    webhook-алерты, периодический запуск/остановка;
  - таймауты HA/TTS: cancel + текстовый fallback, `tts_timeouts_total`; ошибка модели host
    (`tts_model_not_loaded`/`model_not_loaded`) не роняет gateway, пишется в `/health.host.last_error`;
  - TTS: недоступен (`fail_tts`), модель не загрузилась, пустой текст пропускается, пустой аудиочанк
    не эмитится;
  - IPC: handshake timeout, model error callback, cancel TTS, reconnect после перезапуска host;
  - mock HA (`scripts/mock_ha.py`: `/api/`, `/api/mcp/assist`, `tools/list`, `tools/call`) и mock LLM
    (`scripts/mock_llm.py`: chat/stream/fail/malformed) протестированы; CI содержит кэш host-сборки;
  - приватность: фраза не попадает в логи/SQLite, маскирование секретов/Bearer, флаги отладки
    выключены во всех оверлеях, `.env`/`models/`/`data/` исключены из git и Docker-образа;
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


## Фактические прогоны (2026-12-24)
- `pytest server/tests -q`: **131 passed** (15.0 с), `python -m compileall -q server scripts` — OK.
- `WS_TOKEN=test docker compose config` — OK (локальный docker daemon отсутствует, образы не собирались).
- 10-минутный soak (`scripts/soak_test.py --duration 600 --sample-s 5`): `ok: true`, 12000/12000
  тиков (600 с, 1×), overrun/underrun/dropped/inserted = 0, CPU 3.43 с (0.57% одного ядра),
  max RSS 87.5 МБ, 121 замер, `client_returncode=0`.
- LLM-сценарии (`scripts/llm_scenarios.py`, mock OpenAI-сервер): 10/10 общих ответов,
  10/10 некорректных ответов обработаны как `LlmError`, 10/10 таймаутов ~121 мс; `ok: true`.
  Повторить с реальным ключом после закрытия 0.1.6 (`--base-url ... --api-key ...`).
- Vosk baseline: реальная модель `vosk-model-small-ru-0.22` — smoke OK; WER/сравнение с GigaAM —
  после записи речевого корпуса и сборки host.
- Не проверено локально (нужны доступы/железо): реальный HA 2026.9 и exposed-сущности (0.1.2–0.1.3),
  Яндекс Музыка (0.1.4), внешний LLM через прокси (0.1.6), сборка SDK/реальные графы A/B/C
  (2.1.1–2.1.3, 2.1.5, 2.2.2, 2.2.4, 2.2.6–2.2.8,
  3.2.3, 3.2.5), реальный EOU/`reply_played`/`suppress_wake_on_reply` (2.2.5, 2.2.9), 24-часовой
  smoke/SLO/нагрузка (5.2.1–5.2.3, 5.2.5), реальная сборка host в Docker (нет daemon).
- `virtual_house` из GigaEdge SDK (`example/offline_assistant/virtual_house/house.py`) не запускался:
  SDK склонирован в `/tmp`, для локальных тестов используется облегчённый `scripts/mock_ha.py`.
