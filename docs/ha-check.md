# Проверка Home Assistant

Дата проверки: 2026-12-24 (с рабочей станции разработки).

| Проверка | Результат |
|---|---|
| Доступность `http://192.168.1.33:8123/` | HTTP 200 |
| Токен HA | отсутствует в окружении → проверить `GET /api/`, версию ≥ 2026.9, `/api/mcp/assist` и `tools/list` невозможно |
| Exposed Assist-сущности | не выгружены (нужен токен и HA 2026.9) |
| Опасные домены | политика: lock/alarm/garage требуют подтверждения в gateway (код) |
| Fallback при недоступном HA | текстовый ответ, музыка/общие вопросы работают (реализовано, тесты) |

## Как завершить проверку
```bash
export HA_URL=http://192.168.1.33:8123
export HA_TOKEN=...
curl -H "Authorization: Bearer $HA_TOKEN" "$HA_URL/api/"          # version
curl -H "Authorization: Bearer $HA_TOKEN" -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' "$HA_URL/api/mcp/assist"
```
Результат и список exposed-сущностей — в `docs/ha-entities.md`.
