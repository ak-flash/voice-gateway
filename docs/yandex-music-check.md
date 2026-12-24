# Проверка Яндекс Музыки

Дата: 2026-12-24.

| Проверка | Результат |
|---|---|
| Токен `YANDEX_MUSIC_TOKEN` | отсутствует в окружении → реальный API не проверялся |
| Поиск/старт/pause/resume/next/volume | реализовано в `server/modules/yandex_music.py`; тесты на fake-backend пройдены |
| Истёкший токен | статус DEGRADED, понятная ошибка/инструкция, маскирование токена — реализовано и покрыто тестом |
| Без токена | модуль DISABLED, gateway и остальные модули работают |

## Как проверить с токеном
```bash
export YANDEX_MUSIC_TOKEN=...
python - <<'PY'
from server.modules.yandex_music import YandexMusicModule
PY
```
(в контейнере: healthcheck `/health` покажет статус модуля; при ошибке авторизации — degraded).

Примечание: реальный API не проверялся (нет токена). Модуль `server/modules/yandex_music.py`
работает через существующий `server/music.py` (yandex_music + ffmpeg);
`python -m pytest server/tests/test_music.py` (fake player) — зелёный.
