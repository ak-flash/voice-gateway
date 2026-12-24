# Проверка Home Assistant

Дата проверки: 2026-12-24 (с рабочей станции разработки).

| Проверка | Результат |
|---|---|
| Доступность `http://192.168.1.33:8123/` | HTTP 200 |
| Токен HA | отсутствует в окружении → проверить `GET /api/`, версию ≥ 2026.9, `/api/mcp/assist` и `tools/list` невозможно |
| Exposed Assist-сущности | не выгружены (нужен токен и HA 2026.9) |
| Опасные домены | реализовано и покрыто тестами: lock/alarm/garage → gateway отвечает «опасное действие», HA не вызывается до подтверждения «да»; «нет»/другая команда отменяет; TTL подтверждения 30 с |
| Fallback при недоступном HA | реализовано и покрыто тестами: timeout/ошибка → cancel + текстовый ответ (`ha_fallback`), музыка/общие вопросы продолжают работать; HA-miss → уточнение или general с пометкой «ушло наружу» |

## Как завершить проверку
```bash
export HA_URL=http://192.168.1.33:8123
export HA_TOKEN=...
curl -H "Authorization: Bearer $HA_TOKEN" "$HA_URL/api/"          # version
curl -H "Authorization: Bearer $HA_TOKEN" -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' "$HA_URL/api/mcp/assist"
```
Результат и список exposed-сущностей — в `docs/ha-entities.md`.
