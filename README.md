# Voice Gateway

Локальный голосовой шлюз для умной колонки Xiaomi Mi Smart Speaker AS09A/L09G: аудио с колонки по
WebSocket → локальный стек GigaEdge SDK (wake word, ASR, EOU, TTS, function calling для Home Assistant) →
маршрутизация команд → Home Assistant (MCP), Яндекс Музыка и внешний OpenAI-совместимый LLM для общих
вопросов. Архитектура, решения и декомпозиция — в [PLAN.md](PLAN.md).

## Структура
- `PLAN.md` — план и трекинг задач этапов 0–5.
- `agent/` — Go-агент колонки (захват/воспроизведение PulseAudio, WS v1, 50 мс кадры, `voice_played`).
- `server/` — Python 3.12/aiohttp `voice-gateway`: WS-транспорт, lease, ребуфер, AEC, intent-router,
  модуль Яндекс Музыки, внешний LLM, TTS-пайплайн, текстовый сток, health/metrics.
- `giga-edge-host/` — C++17 host графов GigaEdge по IPC v1: реальный SDK-движок
  (`--sdk --models`, graph A/B/C) и stand-in для dev/тестов, см. `giga-edge-host/README.md`.
- `config/` — `config.yaml`, оверлей графов `config/overlay/`, `models.lock` с ревизиями/хэшами моделей.
- `scripts/` — `apply_overlay.py`, `gen_models_lock.py`, `make_test_wavs.py`, `ws_test_client.py`,
  `soak_test.py`, `llm_scenarios.py`, `mock_ha.py`, `mock_llm.py`, `vosk_benchmark.py`
  (baseline Vosk для сравнения с GigaAM v4), `spotter_music_test.py` и `aec_music_test.py`
  (ложные wake на музыке и синтетический AEC+graph A).
- `docs/` — решения, протоколы WS/IPC, проверки HA/музыки/лицензий, SLO, приёмка.
- `tests/` — обезличенный корпус фраз и тестовые WAV.

## Быстрый старт (локально, mock host)
```bash
python3.12 -m venv .venv
.venv/bin/pip install -r server/requirements-dev.txt
cp .env.example .env && chmod 600 .env
# в .env обязательно задать WS_TOKEN; для локального прогона GIGAEDGE_HOST_MODE=mock
.venv/bin/python -m server.app
# в другом терминале:
.venv/bin/python -m pytest server/tests -q
.venv/bin/python scripts/ws_test_client.py --token <WS_TOKEN> --duration 5
# локальные mock-сервисы (HA MCP и OpenAI-совместимый LLM) для ручных проверок:
.venv/bin/python scripts/mock_ha.py --port 8124
.venv/bin/python scripts/mock_llm.py --port 9000
.venv/bin/python scripts/llm_scenarios.py            # 10 общих / 10 некорректных / 10 таймаутов
.venv/bin/python scripts/soak_test.py --duration 600 # WS soak + CPU/RSS/потери
```
Проверки: `make lint`, `make test`, `make host`, `make host-cmake`. WS слушает `:8765/ws`,
health/metrics — `:8080/health`, `/ready`, `/metrics`, `/last` (opt-in). На `.30` порт 8765 занят
сервисом AI Панель — для Compose задайте `WS_PUBLISH_PORT=8767` (см. `docs/network-check.md`).

Отладочная страница (read-only): `http://<host>:8080/debug/ui` — состояние host/WS/музыки/LLM,
счётчики, ребуфер, AEC, TTS-очередь, алерты, последний ответ (если включён `/last`) и маскированный
конфиг. Данные отдаёт `/debug` (JSON); мутаций, форм и секретов на странице нет. Страница живёт
на health-порту без отдельной авторизации — держите его в LAN/Tailscale; при `LAST_TEXT_ENABLED=true`
она показывает последний ответ, как и `/last`.

Агент колонки (кросс-сборка и проверка подключения без PulseAudio):
```bash
cd agent
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -o ../build/agent-amd64 .
CGO_ENABLED=0 GOOS=linux GOARCH=arm64 go build -trimpath -o ../build/agent-arm64 .
# синтетический источник 50-мс кадров (40 кадров = 2 с) против локального gateway:
../build/agent-amd64 --server ws://127.0.0.1:8765/ws --token <WS_TOKEN> \
  --test-source --test-frames 40 --capture speex
```

Текстовый сток: `/last` по умолчанию выключен (`LAST_TEXT_ENABLED=true` включает); лог info пишет
только источник и длину без фраз; HA notify включается `HA_NOTIFY_ENABLED=true` + `HA_URL`/`HA_TOKEN`.

## Vosk baseline (тесты без GigaEdge SDK)

Для локального сквозного тестирования и будущего сравнения WER с GigaAM v4 добавлен Vosk
(`GIGAEDGE_HOST_MODE=vosk`): ASR — реальный Vosk, HA/TTS — mock-заглушки.
```bash
.venv/bin/pip install -r server/requirements.txt
mkdir -p models
curl -L -o /tmp/vosk-model-small-ru-0.22.zip \
  https://alphacephei.com/vosk/models/vosk-model-small-ru-0.22.zip
unzip -q /tmp/vosk-model-small-ru-0.22.zip -d models/
# бенчмарк по WAV 16 кГц моно PCM16 (эталон — одноимённый .txt рядом с WAV):
.venv/bin/python scripts/vosk_benchmark.py --model models/vosk-model-small-ru-0.22 --wav-dir tests/data
# gateway с Vosk: WS_TOKEN=test GIGAEDGE_HOST_MODE=vosk VOSK_MODEL_DIR=./models/vosk-model-small-ru-0.22 .venv/bin/python -m server.app
```
Подробнее и фактические замеры — `docs/asr-benchmark.md`. В production MVP ASR — GigaAM v4 в `giga-edge-host`.

## GigaEdge SDK, модели и host на `.30`
1. Собрать SDK pinned commit `2b6ffad3c4f07be7a1447f267c1e12009698c6eb` пресетом `offline_assistant`
   (CMake ≥ 3.26, GCC ≥ 11; ~30 мин зависимостей) — см. `docs/gigaedge-build.md`.
2. Скачать модели `ai-sage/GigaEdge-Models` (~542 МБ) и `ai-sage/GigaEdge-LLM` (~91 МБ) в `models/`
   и применить оверлей: `python scripts/apply_overlay.py --models models` (обязательно после каждого
   обновления моделей; веса в git не коммитятся, ревизии/размеры/sha256 — в `models.lock`).
3. Собрать реальный `giga-edge-host` с `-DGIGAEDGE_USE_SDK=ON` (шаги в `giga-edge-host/README.md`),
   запустить с `--sdk --models /path/to/models --ha-url ... --socket /run/voice-gateway/gigaedge.sock`
   (токен HA — в `GIGA_EDGE_HA_TOKEN`), в `.env` задать `GIGAEDGE_HOST_MODE=ipc`.
   Без `--sdk`/`--models` доступен stand-in режим (эмуляция графов A/B/C для dev/тестов).

## Docker Compose на `.30`
```bash
cp .env.example .env && chmod 600 .env   # WS_TOKEN, YANDEX_MUSIC_TOKEN, OPENAI_API_KEY, HA_TOKEN/HA_URL
docker compose build
docker compose up -d
docker compose ps
curl -s http://127.0.0.1:8080/health
```
Сервисы: `gateway` (порты `WS_PUBLISH_PORT`/`HEALTH_PUBLISH_PORT`, тома `models/` ro и `data/`),
`giga-edge-host` (multi-stage образ с реальным GigaEdge SDK, `--sdk --models /models`,
`GIGAEDGE_HA_TOKEN`, общий volume `gigaedge-run` для Unix socket, лимиты CPU/RAM, restart
unless-stopped, healthcheck и ротация json-логов). Образы имеют фиксированные имена
`voice-gateway/gateway:local` и `voice-gateway/giga-edge-host:local`.
Универсальный деплой (обычный Compose, без оркестратора) — `deploy/README.md`: конфиг, модели,
сборка, проверка, обновление. Вариант «только образы» для Dockge/Portainer/другого хоста —
`docker-compose.prebuilt.yml`. На `.30` собраны и проверены оба образа (`gateway` 691 МБ,
`giga-edge-host` 143 МБ), полный стек работает с `models/` ro и `virtual_house`; `docker compose
config` валиден для обоих файлов.

## Секреты и настройки
- `.env` — права `0600`, вне git/образов; `.env.example` — только заглушки. `WS_TOKEN` обязателен
  (исключение — явный `ALLOW_INSECURE=1` для локальной отладки).
- `YANDEX_MUSIC_TOKEN` — без токена модуль музыки в состоянии `disabled`, остальной контур работает;
  при истёкшем токене — `degraded` с инструкцией переавторизации.
- `LLM_ENABLED=true` + `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_MODEL`, опционально `HTTP_PROXY`.
  Без ключа общие вопросы получают отказ, HA и музыка работают. `OPENAI_BASE_URL` обязан быть HTTPS
  (кроме `LLM_ALLOW_INSECURE_HTTP=true` для локальных тестов), без credentials и private/loopback/
  link-local адресов; redirects запрещены. Таймауты: `LLM_TIMEOUT_S`, `TTS_TIMEOUT_S`; мониторинг:
  `MONITOR_INTERVAL_S`, `ALERT_WEBHOOK_URL`.
- HA: `HA_URL`/`HA_TOKEN` для текстового notify, `GIGAEDGE_HA_URL`/`GIGAEDGE_HA_TOKEN` для host
  (MCP `/api/mcp/assist`, HA ≥ 2026.9, exposed Assist-сущности — первичный allowlist).
- Конфиг: `config/config.yaml` + переменные окружения (env имеет приоритет), валидация на старте с
  понятными ошибками (`server/core/config.py`).

## troubleshooting и восстановление
- `/ready` = 503: проверьте handshake host (сокет существует, права 0660, процесс жив) и логи
  `ipc-host`; при `GIGAEDGE_HOST_MODE=mock` ready всегда true после старта.
- 401/409 на `/ws`: неверный `WS_TOKEN` / уже есть активный клиент (lease одного WS-клиента);
  после обрыва lease освобождается, сессия и состояние музыки в gateway сохраняются.
- Битая длина/версия кадра: gateway отвечает `error` и закрывает WS (1002; огромный кадр — 1009).
- Нет звука TTS/ошибка host: ответ не теряется — доставляется текстом (`/last`, лог, HA notify опц.).
- Музыка: проверьте `YANDEX_MUSIC_TOKEN`, ffmpeg и `/health` (модуль `yandex_music`); без токена
  статус `disabled` — это не падение gateway.
- Модели обновлены: повторите `scripts/apply_overlay.py --models models` (проверьте, что
  `current_room`, `local_debug_enabled: false`, `debug_dump_prompt: false` на месте) и перезапустите host.
- SQLite (`DATA_DIR/gateway.sqlite`): журнал только метаданных (без текстов промптов/фраз), retention
  и backup (`Journal.backup`) — см. `server/core/storage.py`; восстановление — заменить файл при
  остановленном gateway.
- Отладка без моделей: `GIGAEDGE_HOST_MODE=mock`, `LOG_LEVEL=DEBUG`, `scripts/ws_test_client.py`
  (режимы `--bad-token`, `--second-client`, `--huge-frame`, `--bad-frame`, `--text`, `--disconnect-after`).
- 24/7: `MEM/CPU` лимиты в Compose, ротация логов, `/metrics` (потери/недобор ребуфера, reconnect,
  ошибки TTS/LLM); сырое аудио и транскрипты по умолчанию не пишутся.

## CI
`.github/workflows/ci.yml`: job `test` — compileall + pytest (включая сборку и IPC-тест C++ host через
g++); job `host-build` — CMake-сборка `giga-edge-host` (stand-in) с кэшем `build/host`. Реальная
сборка с GigaEdge SDK выполняется на `.30` по `docs/gigaedge-build.md`.

## Лицензия
MIT — см. [LICENSE](LICENSE). Проект основан на идеях и исходном коде
[takt-speaker](https://github.com/Pavel-Danilin/takt-speaker) (MIT), upstream commit
`ce99d2e2224577945629312a74bfdf7044b21b36`; локальный voice-стек — [GigaEdge SDK](https://github.com/salute-developers/giga-edge-sdk)
(MIT, commit `2b6ffad3c4f07be7a1447f267c1e12009698c6eb`). Лицензии моделей/голосов — `docs/gigaedge-licenses.md`.
