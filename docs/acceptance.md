# Приёмка MVP

Статус: выполняется по мере реализации. Дата локальных прогонов: 2026-12-24; дополнено 2026-12-25
(проверки на `.30`, модели HF, агент, GigaEdge SDK, реальный host-sdk, `virtual_house`) и 2026-12-26
(Docker-образы и полный Compose-стек).

## Что проверено на `.30` (2026-12-25)
- **Окружение и сеть (0.1.5)** — `192.168.1.30` (AMD Ryzen 5 4500U, `nproc=4`, 16 ГБ RAM,
  DockerUbuntu-VM): `.33:8123` → 200; `.30:8765` занят AI Панелью (pm2-root); `.30:8080` свободен;
  `.30:8888` (gost) отвечает 407 без логина; Tailscale Running/TUN; `ufw` выключен. Подробно —
  `docs/network-check.md`. В Compose добавлены `WS_PUBLISH_PORT`/`HEALTH_PUBLISH_PORT`.
- **Модели HF (0.2.3)** — скачаны `GigaEdge-Models` и `GigaEdge-LLM` во `/tmp/opencode/hf-models`;
  `scripts/verify_models.py` → `files ok=88 bad=0 missing=0`, `meta parts ok=11 bad=0`; в `models.lock`
  добавлены `lib_version`; оверлей применён, вложенные debug-флаги выключены. Подробно —
  `docs/models-verify.md`.
- **Сборка GigaEdge SDK (2.1.1)** — pinned commit `2b6ffad3c4f07be7a1447f267c1e12009698c6eb`, пресет
  `offline_assistant`, `linux_x86_64`: `EXIT=0`, ~42 мин, `build_linux_x86_64` 3.3 ГБ, `install` 193 МБ
  (154 библиотеки). Обходы GCC 15 описаны в `docs/gigaedge-build.md`.
- **Демо `offline_assistant_demo` (2.1.2)** — проверено без микрофона:
  - `--text` через `virtual_house` (`:8124`, модель `/tmp/opencode/demo-model-real`):
    «включи свет в спальне» → `Включил свет в спальне.`, `Свет в спальне` `on_off=true`, TTS отработал;
  - `--wav` (WAV «Гига Ёж, включи свет в спальне.» из синтетического корпуса): `>> request: включи
    свет в спальне.` → `>> answer: Включил свет в спальне.` → `>> sound: 219 ms after the answer`,
    `on_off=true`; на синтетике без wake word — `no answer` (ожидаемо).
- **`giga-edge-host` на реальном SDK (2.1.3)** — собран `build/host-sdk/giga-edge-host`
  (`-DGIGAEDGE_USE_SDK=ON`, `--version` → `0.1.0-sdk`, ldd только системные библиотеки): загрузка
  `meta.json`/частей, `RuntimeManager` для graph A/B/C, MCP HTTP `ha`, personalization, TTS
  `SynthesizedAudio`. `scripts/apply_overlay.py` пишет `function_calling/model/runtime.yaml` и
  `tts/model/runtime.yaml` (self-contained runtime root для отдельных графов B/C).
  - Интеграционный IPC-тест (`/tmp/opencode/test_host_sdk.py`): `hello_ack.capabilities` =
    `["asr","ha","tts","ipc","sdk"]`; `text_request` «включи свет в спальне» → `assistant_result`
    «Включил свет в спальне.» (`tool_called=true`), `Свет в спальне` `on_off=true`;
    `tts_request` → `tts_start` / 8×`tts_audio`+binary (206 848 байт, 24000 Гц f32le) / `tts_end`.
  - Аудиотракт (`/tmp/opencode/test_host_audio.py`): 40×50 мс тишины через
    `audio_start/audio_chunk/audio_stop` → `session_event REPLY`; после этого HA-команда работает;
    реальные `asr` (ms ~1759), `eou` (~6), `spotter` (~12) загружены; `arecord` не запускался
    (`CHILDREN_DURING_AUDIO none`, `which arecord` пуст).
- **Wake word / ASR / EOU (2.2.2, 2.2.4 частично, 2.2.5)** — синтетический корпус 15 фраз
  (`tests/corpus/phrases.yaml`) с wake word «Гига Ёж», синтезирован GigaEdge TTS, подан 50-мс тиками
  в host-sdk (реальные spotter/asr/eou):
  - wake word 15/15, `query_text` 15/15, WER avg **0.011** / max 0.167 («50 процентов» → «50%»);
  - latency конец речи → `query_text`: p50 **1033 мс**, p95 **1205 мс**, max 1252 мс;
  - RSS/HWM host-sdk (A+B+C) **743 МБ**, 25 потоков; CPU по фазам распознавания 28.6% одного ядра;
  - Vosk baseline на тех же WAV: WER avg **0.14** (raw), latency p50 931 мс, RTF 0.189; с
    `filter_wake` WER avg ~0.20. Подробно — `docs/asr-benchmark.md`.
  - EOU/краевые случаи (`/tmp/opencode/test_eou.py`): 5 с тишины → только `REPLY`; валидная фраза
    после тишины распознана; короткая речь «Гига Ёж.» → `STARTED` без `query_text`; пауза 1.2 с
    внутри команды завершает фразу по первой части («включи свет.»); 5 с шума → только `REPLY`;
    обрыв посреди речи (`audio_stop` на 1 с) не ломает хост — следующая команда распознана.
  - Ложные срабатывания spotter на музыке (2.2.7): `scripts/spotter_music_test.py` подал **600 с**
    потока SomaFM (Groove Salad, 16 кГц моно) в реальном host-sdk; **0 `STARTED` и 0 `query_text`**
    за 10 минут аудио, положительный контроль после прогона — 1 `STARTED`/1 `query_text`.
    Порог spotter и ducking не менялись. Это источник-уровневый тест (аудио подано напрямую, не через
    колонку/микрофон); акустическое эхо и реальная музыка в комнате — в 2.2.6/2.2.7 на железе.
  - Ограничение: реальные записи человеческой речи/микрофон/шум не проверялись; `--wav`-прогон всего
    корпуса через демо не выполнялся (только один WAV + отдельный IPC-прогон корпуса).
- **Graph B / MCP HA (3.2.1, 3.2.5 частично)** — отдельный `Runtime` `function_calling` с
  `runtime.yaml`, `mcp_http`+`web_transport_curl`+`smart_home_ha`, `current_room` («Гостиная»),
  каталог 60 с. На `virtual_house` (`http://127.0.0.1:8124/api/mcp/assist`, токен `virtual-house`):
  5 HA-команд «включи/выключи свет в спальне» → `tool_called=true`, `on_off` меняется true/false,
  latency `latency_ms` p50 **650–800 мс**, p95 **950–1250 мс**; загрузка A+B+C + первый HA-запрос
  ~4.6–5.0 с, RSS ~653 МБ, HWM ~716–717 МБ, idle CPU 1.5–2.0%. Подробно — `docs/perf.md`.
  Дополнительно прогнано **30 HA-команд** на `virtual_house` (свет/яркость, розетки, шторы,
  жалюзи, ворота, климат, датчик температуры, сцена): 29/30 с tool call, `unknown_function=0`,
  latency p50 **698.8 мс**, p95 **1150.1 мс** (первая команда 6.2 с — холодная загрузка);
  сцена «доброе утро» не отработала: `virtual_house` не отдаёт сцены как MCP-tool, в реальном HA
  сцены должны идти через `HassTurnOn`/script — это нужно проверить на реальном HA.
  Реальный HA не проверялся (нет токена): 30 команд (3.2.3), ASR→MCP на реальном HA и
  `current_room` на реальных сущностях остаются внешним долгом.
- **TTS / graph C (4.1.5, 4.1.6)** — A/B 10 фраз для `voice_1` и `voice_2` в отдельных процессах
  host-sdk: first chunk p50 235/250 мс, p95 350/300 мс; конец фразы p50 599/550 мс; RTF wall p50
  0.275/0.273, RTF генерации 0.159/0.145; CPU ~250% одного ядра. Выбран **`voice_2`** (default
  базового конфига и персонажа `male`, быстрее завершает фразу, ниже p95 первого чанка); дефолт
  gateway/host (`voice_2`) обновлён. Лицензии зафиксированы в `docs/gigaedge-licenses.md`
  (юридическая проверка TTS-данных до production остаётся). Субъективное прослушивание не
  выполнялось. Известное ограничение SDK: переключение голоса в одном процессе после первого
  синтеза зависает (задокументировано в `giga-edge-host/README.md`).
- **Стыки фраз / очередь TTS (4.1.4 частично)** — 4 последовательные фразы в одном host-процессе:
  5.78 с аудио, все `tts_start`/`tts_end` по одному, сумма сегментов равна склейке (потерь/разрывов
  нет). Burst из 4 `tts_request` без пауз: порядок q0→q3 сохранён, первые чанки 200/750/1250/1900 мс.
  При этом обнаружен и исправлен баг host: одиночный `pending_text_c_` перезаписывался, а новый
  текст во время синтеза предыдущей фразы мог подвесить graph C; теперь graph C имеет очередь и
  синтезирует строго по одной фразе. После исправления `test_host_sdk.py` снова PASS.
- **AEC3, синтетическое эхо (2.2.6, не закрыта)** — `server/aec.py` на 60 с музыки SomaFM с
  искусственным эхом (задержка 40 мс, −6 дБ, белый шум): ERLE после 10 с сходимости **36.9 дБ**
  (`last_erle_db` 34.4), `gain_override=1.0`. Это проверка интеграции/алгоритма, не реального
  акустического тракта; тест с колонкой/музыкой в комнате остаётся.
  Дополнительно `scripts/aec_music_test.py` (20 с, эхо 0.5 = −6 дБ, задержка 40 мс, near-end —
  синтезированная «Гига Ёж, включи свет в спальне.») прогнан через AEC3 и graph A:
  ERLE **37–40 дБ**; при near-end **1.0×TTS** (near RMS 2078 → 673, −9.8 дБ) 1 `STARTED`,
  распознано «свет в спальне.»; при **0.6×TTS** (1912 → 291, −16.4 дБ) wake нестабилен, ASR дал
  «Спасибо.» — AEC3 ослабляет тихую near-end речь. Увеличение `gain_override` до 4 и 11 не
  помогает при 0.6× (wake 0), а при 1.0× работают оба — узкое место не выходное усиление, а
  level-dependent подавление near-end. Порог неустойчив: 0.7× — обрывок «С», 0.8× — wake 0,
  0.9–1.0× — корректный текст; смена `stream_delay_ms` 0/20/60 не помогает. **2.2.6 не отмечена**:
  нужен реальный акустический тракт/колонка и настройка AEC (порог/подавление), а не только gain.
- **Docker-образы и Compose (2.1.5)** — на `.30` Docker доступен (`paseo` добавлен в группу
  `docker`). `docker compose build` → `voice-gateway/gateway:local` 691 МБ,
  `voice-gateway/giga-edge-host:local` 143 МБ; `docker run ... --version` → `0.1.0-sdk`.
  Полный стек (`models/` ro, `GIGAEDGE_HOST_MODE=ipc`, `virtual_house` как HA):
  - оба контейнера `healthy`, `/ready` = 200, `/debug` → `host.connected=true`,
    `alerts.host.state=ok`, `alerts.ha.state=ok`;
  - WS-текст «включи свет в спальне» → `assistant_reply` «Включил свет в спальне.» (`source=ha`),
    TTS 82 432 байта, `ha_requests_total=2`, `tts_requests_total=2`;
  - ресурсы: host ~962 МБ RSS (лимит 2 ГБ), idle CPU ~2.3 %, gateway ~33 МБ.
  Найден и исправлен баг: gateway не монтировал общий volume `gigaedge-run`, из-за чего IPC не
  подключался (исправлено в обоих compose). Первая сборка host падала на отсутствии `curl` в stage
  SDK — добавлен. Вариант `docker-compose.prebuilt.yml` проверен отдельно: gateway в mock-режиме,
  `/health` 200, WS 40×50 мс. Задача 2.1.5 отмечена.

## Что проверено локально (2026-12-24, рабочая станция/CI)
- `python -m pytest server/tests -q`: **135 passed** (Python 3.13, `.venv`, 2026-12-26, 16.9 с),
  `python -m compileall -q server scripts` — OK.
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
  - C++ `giga-edge-host`: компиляция g++, реальный Unix-socket IPC с `GigaEdgeIpcHost`
    (text_request/assistant_result, unknown_function, TTS 4×1600 float32 + binary, audio 1 с →
    `STARTED`/`query_text`/`REPLY`, voice_played, bad handshake, перезапуск host и reconnect);
    в CI также сборка host;
  - overlay конфигов: deep merge, сохранение ключей/`current_room`, `local_debug_enabled: false`,
    `debug_dump_prompt: false`, stub-графы, генерация standalone `runtime.yaml` для graph B/C
    (`num_threads`, `llm_pool`, MCP-окружение), двойные кавычки строк (yaml-cpp);
  - журнал SQLite: только метаданные, retention, backup/restore;
  - опасные домены lock/alarm/garage: подтверждение «да»/отмена «нет», без подтверждения HA не вызывается;
  - read-only отладка `/debug` + `/debug/ui`: статус host/WS/lease, счётчики, ребуфер/AEC/TTS-очередь,
    алерты, маскирование токенов музыки/LLM/HA и credentials в `base_url`, отсутствие форм/мутаций;
    живой прогон на mock-host (`/debug` 200 JSON, `/debug/ui` 200 `text/html`);
  - мониторинг: `/health` содержит `alerts` (host/ha/music/llm), переходы ok↔down/degraded и recovery,
    webhook-алерты, периодический запуск/остановка;
  - таймауты HA/TTS: cancel + текстовый fallback, `tts_timeouts_total`; ошибка модели host
    (`tts_model_not_loaded`/`model_not_loaded`) не роняет gateway, пишется в `/health.host.last_error`;
  - TTS: недоступен (`fail_tts`), модель не загрузилась, пустой текст пропускается, пустой аудиочанк
    не эмитится;
  - IPC: handshake timeout, model error callback, cancel TTS, reconnect после перезапуска host;
  - mock HA (`scripts/mock_ha.py`) и mock LLM (`scripts/mock_llm.py`) протестированы;
  - приватность: фраза не попадает в логи/SQLite, маскирование секретов/Bearer, флаги отладки
    выключены во всех оверлеях, `.env`/`models/`/`data/` исключены из git и Docker-образа;
  - Vosk baseline: `VoskAsr`, `VoskHost` E2E по WS (`GIGAEDGE_HOST_MODE=vosk`), валидация
    `VOSK_MODEL_DIR`/`VOSK_WAKE_WORDS` (fake Vosk).
- Smoke `scripts/ws_test_client.py` на запущенном gateway (mock): stream 50 мс, `--bad-token` → 401,
  `--second-client` → 409, `--huge-frame` → 1009, `--bad-frame` → 1002, `--disconnect-after` →
  reconnect/session_id `s1`, `--text "пауза"` → ответ/TTS.
- Smoke gateway ↔ C++ host stand-in (`GIGAEDGE_HOST_MODE=ipc`): `/ready` true, поток 1.5 с →
  `query_text` от host → ответ музыки → `voice_bytes=12800`, reconnect после рестарта host.
- Go-агент: Go 1.24.0 (`/tmp/opencode/go`): `gofmt`, `go vet ./...`, `go test ./...` — OK;
  собраны `agent-amd64` и `agent-arm64` (`CGO_ENABLED=0`). Подключение к локальному gateway с
  `--test-source --test-frames 40` (40×50 мс, порт 18765) — OK. Подключение к колонке и поток
  с `.30` не проверялись.
- Vosk реальная модель `vosk-model-small-ru-0.22` (`vosk==0.3.45`): `tests/data` (4 синтетических
  WAV без речи) — latency 0.24–0.46 с, RTF 0.13–0.46; синтетический речевой корпус — см. выше.
- Docker: `WS_TOKEN=test docker compose config` и `docker compose -f docker-compose.prebuilt.yml
  config` — exit 0; образ gateway и prebuilt-стек проверены в mock-режиме (health, `/debug/ui`, WS).

## Что не проверено (нужны доступы/железо)
- Реальный HA-токен, `/api/mcp/assist`, `tools/list`, exposed Assist-сущности (0.1.2–0.1.3),
  30 HA-команд (3.2.3), замер ASR→MCP на реальном HA (3.2.5).
- Реальный токен Яндекс Музыки и API (0.1.4); реальный ключ внешнего LLM через прокси (0.1.6).
- Реальные записи речи/микрофон/шум: WER на живом голосе, отдельный замер внутренней ASR-latency,
  `--wav`-прогон всего корпуса через демо (2.2.4, 5.2.1).
- Реальный акустический AEC и запас по уровню near-end речи (2.2.6), spotter при музыке/радио
  через колонку и микрофон (2.2.7),
  `voice_played`→`reply_played`/`suppress_wake_on_reply` (2.2.9); в 4.1.4 остались ducking/AEC
  при живой музыке и возврат `voice_played` (стыки фраз и задержка первого чанка проверены).
- Подключение колонки и поток с `.30`, 24-часовой smoke и 24/7 нагрузка (1.1.5, 5.2.1–5.2.3),
  SLO на реальных замерах (5.2.5).
- Реальный API Яндекс Музыки и LLM→streaming→TTS (3.4.2) с живыми ключами.

## Реальные E2E-сценарии (после доступов)
1. Wake word «Гига Ёж» → HA-команда (свет/яркость/климат/шторы/сцены/датчики) → ответ голосом,
   проверка `voice_played`.
2. Музыка: поиск, пауза, далее, громкость, стоп; ducking на TTS; reconnect колонки.
3. Общий вопрос → внешний LLM → TTS; при отключённом ключе — текстовый отказ, HA/музыка живы.
4. Неизвестная фраза → уточнение; HA `UNKNOWN_FUNCTION` → каскад general (пометка «ушло наружу»).
5. Отказ TTS/host → ответ через текстовый сток без потери сессии.
6. Smoke 24 ч: обрывы сети/HA/LLM/колонки, перезапуск контейнеров, ротация логов, отсутствие
   фраз/промптов/секретов в логах и сырого аудио на диске.

## Дополнительные фактические прогоны (2026-12-24)
- 10-минутный soak (`scripts/soak_test.py --duration 600 --sample-s 5`): `ok: true`, 12000/12000
  тиков (600 с, 1×), overrun/underrun/dropped/inserted = 0, CPU 3.43 с (0.57% одного ядра),
  max RSS 87.5 МБ, 121 замер, `client_returncode=0`.
- LLM-сценарии (`scripts/llm_scenarios.py`, mock OpenAI-сервер): 10/10 общих ответов,
  10/10 некорректных ответов обработаны как `LlmError`, 10/10 таймаутов ~121 мс; `ok: true`.
  Повторить с реальным ключом после закрытия 0.1.6 (`--base-url ... --api-key ...`).
