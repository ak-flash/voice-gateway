# Docker-деплой (универсальный)

Стек из двух контейнеров:

| Сервис | Роль | Порты |
|---|---|---|
| `giga-edge-host` | GigaEdge SDK, wake/ASR/EOU/HA MCP/TTS, Unix socket | нет наружу |
| `gateway` | WS-транспорт, музыка, LLM, текстовый fallback, health/metrics/debug | `${WS_PUBLISH_PORT}`, `${HEALTH_PUBLISH_PORT}` |

Dockge, Portainer, systemd — только способы запустить один и тот же compose. Основной путь —
обычный `docker compose`; оркестратор не обязателен.

## Требования

- Docker Engine 24+ и Compose v2 (`docker compose version`).
- 4 ГБ RAM свободно (host ~1 ГБ + gateway); 10+ ГБ диска на образы и build cache
  (SDK собирается внутри образа).
- Модели GigaEdge в `models/` (в git не входят).
- Доступ к Docker daemon: пользователь в группе `docker` или `sudo`.

## 1. Конфигурация

```bash
cd /path/to/voice-assistant
cp .env.example .env
chmod 600 .env
$EDITOR .env
```

Минимум для запуска: `WS_TOKEN`. Для полного сценария — `YANDEX_MUSIC_TOKEN`,
`GIGAEDGE_HA_TOKEN`/`HA_TOKEN`, `OPENAI_API_KEY` + `LLM_ENABLED=true`.

Ключевые переменные:

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `WS_TOKEN` | — (обязателен) | токен колонки/агента для `/ws` |
| `WS_PUBLISH_PORT` | `8765` | внешний порт WS; если занят — `8767` |
| `HEALTH_PUBLISH_PORT` | `8080` | health/metrics/debug |
| `MODELS_DIR` | `./models` | каталог моделей на хосте |
| `DATA_DIR` | `./data` | SQLite/данные на хосте |
| `GATEWAY_IMAGE` | `voice-gateway/gateway:local` | имя/тег образа gateway |
| `GIGAEDGE_HOST_IMAGE` | `voice-gateway/giga-edge-host:local` | имя/тег образа host |
| `GIGAEDGE_HOST_MODE` | `ipc` | `ipc` для реального host, `mock`/`vosk` для отладки |
| `GIGAEDGE_HA_URL` | `http://192.168.1.33:8123/api/mcp/assist` | MCP Assist HA для host |
| `GIGAEDGE_HA_TOKEN` | — | long-lived token HA для host |
| `HA_URL`/`HA_TOKEN` | — | HA notify и текстовый fallback |
| `YANDEX_MUSIC_TOKEN` | — | Яндекс Музыка |
| `LLM_ENABLED`/`OPENAI_*` | `false` | внешний OpenAI-совместимый LLM |
| `HTTP_PROXY`/`NO_PROXY` | — | прокси для LLM; LAN/HA — в `NO_PROXY` |

Относительные `MODELS_DIR`/`DATA_DIR` считаются от каталога compose-файла. Для внешнего
оркестратора (Dockge/Portainer) задавайте абсолютные пути.

## 2. Модели

```bash
hf download ai-sage/GigaEdge-Models --include "*/*" --local-dir models
hf download ai-sage/GigaEdge-LLM --include "*/*" --local-dir models
cp /path/to/giga-edge-sdk/example/offline_assistant/model/meta.json models/
.venv/bin/python scripts/apply_overlay.py --models models
```

Проверка: `models/meta.json`, `models/function_calling/model/runtime.yaml`,
`models/tts/model/runtime.yaml`, каталоги `asr core eou offline_assistant spotter tts`.
Оверлей обязателен после каждого обновления моделей (см. `docs/gigaedge-build.md`).

## 3. Сборка и запуск (из исходников)

```bash
docker compose build          # первая сборка host ~40 мин (GigaEdge SDK), gateway ~1 мин
docker compose up -d
docker compose ps
```

`make docker-build`, `make docker-up`, `make docker-down`, `make docker-logs`,
`make docker-health` — те же действия.

## 4. Проверка

```bash
curl -s http://127.0.0.1:8080/health | python3 -m json.tool
curl -s http://127.0.0.1:8080/ready
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/debug/ui
.venv/bin/python scripts/ws_test_client.py --url ws://127.0.0.1:8765/ws \
  --token "$WS_TOKEN" --duration 2
```

Ожидается: `/health` 200, `ready: true`, `host.connected: true`, `host.mode: ipc`,
`alerts.host.state: ok`; `/debug/ui` показывает компоненты, WS/lease, счётчики, ребуфер,
AEC/TTS, алерты и маскированный конфиг. Подключение колонки — `ws://<host>:<WS_PUBLISH_PORT>/ws`.

## 5. Обновление и откат

```bash
git pull
docker compose build
docker compose up -d
```

Откат: `git checkout <commit>` → `docker compose build` → `docker compose up -d`.
Данные в `DATA_DIR` и модели в `MODELS_DIR` при этом не трогаются.

## 6. Вариант «только образы»

Если образы уже собраны или лежат в registry, build-контекст не нужен:

```bash
docker compose -f docker-compose.prebuilt.yml --env-file .env up -d
```

Файл использует те же env и образы, но без секции `build`. Подходит для любого оркестратора.
Перенос образов без registry:

```bash
docker save voice-gateway/gateway:local voice-gateway/giga-edge-host:local | gzip > vg-images.tgz
# на другом хосте:
gunzip -c vg-images.tgz | docker load
```

## 7. Dockge / Portainer (опционально)

Dockge и Portainer не обязательны; они просто запускают `docker-compose.prebuilt.yml`.

1. Соберите образы на хосте: `docker compose build` (или загрузите из registry через
   `GATEWAY_IMAGE`/`GIGAEDGE_HOST_IMAGE`).
2. Dockge → New Stack (имя `voice-assistant`) → вставьте `docker-compose.prebuilt.yml`.
3. Environment: вставьте `.env.example`, заполните токены и **абсолютные**
   `MODELS_DIR`/`DATA_DIR` (compose в Dockge живёт в своём каталоге); порт WS на `.30` —
   `8767` (8765 занят).
4. Deploy. Обновление: `git pull` + `docker compose build` на хосте, затем Restart стека.
   Если образы в registry — Update/Pull.

Portainer: Stacks → Add stack → Web editor, тот же compose и env; либо Git repository
с `docker-compose.prebuilt.yml`.

## 8. Если не поднимается

- `host` restartloop/unhealthy: `docker compose logs giga-edge-host`; чаще всего нет `models/`,
  не применён overlay (`runtime.yaml`) или не хватает RAM (лимит 2 ГБ).
- `gateway` не видит host: оба сервиса должны быть в одном compose-проекте (общий volume
  `gigaedge-run`), `GIGAEDGE_HOST_MODE=ipc`.
- LLM 407/timeout: `HTTP_PROXY` должен быть доступен из контейнера, LAN/HA — в `NO_PROXY`.
- Порт занят: поменяйте `WS_PUBLISH_PORT`/`HEALTH_PUBLISH_PORT` в `.env`.
- `/debug/ui` показывает `not ready`: смотрите `alerts` и `host.last_error` на той же странице.
- Permission denied на Docker socket: добавьте пользователя в группу `docker` или используйте `sudo`.

## 9. Безопасность

- `.env` с токенами — `chmod 600`, вне git и образа.
- Наружу публикуйте только нужные порты; health/debug не имеют отдельной авторизации —
  держите в LAN/Tailscale. При `LAST_TEXT_ENABLED=true` `/debug` показывает последний ответ.
- HA-токен — long-lived token с минимальными правами; опасные домены требуют голосового
  подтверждения в gateway.
