# Деплой в Dockge (хост `.30`)

Стек из двух контейнеров: `giga-edge-host` (C++/GigaEdge, Unix socket + модели) и `gateway`
(Python, WS/HTTP). Образы собираются на хосте из этого репозитория, Dockge только запускает их —
build-контекст внутри контейнера Dockge не нужен.

## 1. Модели

`models/` в git не хранится. Разложите модели и примените оверлей конфигов (см.
`docs/gigaedge-build.md`):

```bash
cd /home/paseo/workspace/voice-assistant
hf download ai-sage/GigaEdge-Models --include "*/*" --local-dir models
hf download ai-sage/GigaEdge-LLM --include "*/*" --local-dir models
cp /path/to/giga-edge-sdk/example/offline_assistant/model/meta.json models/
.venv/bin/python scripts/apply_overlay.py --models models
```

Проверка: `models/meta.json`, `models/function_calling/model/runtime.yaml`,
`models/tts/model/runtime.yaml`, `models/asr`, `models/core`, `models/spotter`, `models/eou`.

## 2. Сборка образов

Нужен доступ к Docker daemon (группа `docker` или `sudo`). Первая сборка `giga-edge-host`
клонирует и компилирует GigaEdge SDK — ~40 мин и ~4 ГБ; gateway собирается за минуту.

```bash
cd /home/paseo/workspace/voice-assistant
cp deploy/dockge/.env.example .env      # заполнить токены, chmod 600
docker compose build
docker image ls | grep voice-gateway    # gateway:local, giga-edge-host:local
```

Если `WS_TOKEN` ещё не задан, для сборки достаточно заглушки:
`WS_TOKEN=build docker compose build`.

## 3. Стек в Dockge

1. Dockge → **New Stack** → имя `voice-assistant`.
2. Compose: вставить содержимое `deploy/dockge/compose.yaml`.
3. Environment: вставить `deploy/dockge/.env.example` и заполнить:
   - `WS_TOKEN` — длинный случайный токен колонки/агента;
   - `YANDEX_MUSIC_TOKEN` — токен Яндекс Музыки;
   - `OPENAI_API_KEY` + `LLM_ENABLED=true` + при необходимости `OPENAI_BASE_URL`/`HTTP_PROXY`;
   - `GIGAEDGE_HA_TOKEN` и `HA_TOKEN` — long-lived token Home Assistant;
   - `GIGAEDGE_HA_URL`/`HA_URL` — адрес HA;
   - `VOICE_GATEWAY_MODELS`/`VOICE_GATEWAY_DATA` — абсолютные пути на хосте.
4. Deploy. Токены хранятся в `.env` стека Dockge (`chmod 600`), не в compose и не в git.

Порты по умолчанию: `8767` → WS (8765 на `.30` занят AI Панелью), `8080` → health/metrics/debug.
Если `8080` занят, поменяйте `HEALTH_PUBLISH_PORT`.

## 4. Проверка

```bash
curl -s http://127.0.0.1:8080/health | python3 -m json.tool
curl -s http://127.0.0.1:8080/ready
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/debug/ui
cd /home/paseo/workspace/voice-assistant && docker compose logs -f giga-edge-host gateway
```

Ожидается: `ready: true`, `host.connected: true`, `host.mode: ipc`, `alerts.host.state: ok`;
на `/debug/ui` видно host/WS/счётчики/ребуфер/AEC/TTS/алерты и маскированный конфиг.
Подключение агента: `ws://192.168.1.30:8767/ws` с `WS_TOKEN`.

## 5. Обновление и откат

```bash
cd /home/paseo/workspace/voice-assistant
git pull
docker compose build
```

Затем в Dockge — **Restart** стека (не **Update**: `pull_policy: never`, образы локальные).
Откат: `git checkout <commit>` → `docker compose build` → Restart.

## 6. Если не поднимается

- `host` unhealthy/restartloop: `docker compose logs giga-edge-host`; чаще всего нет `models/`,
  не применён overlay (`runtime.yaml`) или не хватает RAM (лимит 2 ГБ).
- `gateway` не видит host: проверьте, что оба контейнера в одном compose-проекте (общий том
  `gigaedge-run`) и `GIGAEDGE_HOST_MODE=ipc`.
- `LLM` 407/timeout: `HTTP_PROXY` должен указывать на прокси, доступный из контейнера
  (`http://192.168.1.30:8888`, нужна авторизация), а LAN/HA — в `NO_PROXY`.
- Порт занят: измените `WS_PUBLISH_PORT`/`HEALTH_PUBLISH_PORT` в env стека.
- `/debug/ui` показывает `not ready`: смотрите `alerts` и `host.last_error` на той же странице.
