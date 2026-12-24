# Voice Gateway

Локальный голосовой шлюз для умной колонки: аудио с колонки по сети → GigaEdge SDK (wake word, ASR, EOU, TTS и function calling для Home Assistant) → маршрутизация команд → Home Assistant (MCP), Яндекс Музыка и внешний LLM.

Подробная архитектура, стек, этапы и декомпозиция задач — в [PLAN.md](PLAN.md).

## Структура репозитория

- `PLAN.md` — план реализации и декомпозиция задач.
- `agent/` — Go-агент захвата аудио на колонке и передачи PCM по WebSocket.
- `server/` — Python/aiohttp-сервер и модули интеграций.
- `giga-edge-host/` (по плану) — C++17 host графов GigaEdge SDK.

## Происхождение

Проект основан на идеях и исходном коде [takt-speaker](https://github.com/Pavel-Danilin/takt-speaker) (автор Pavel Danilin), распространяемого под лицензией MIT.
Локальный voice-стек строится на [GigaEdge SDK](https://github.com/salute-developers/giga-edge-sdk) (MIT).

- Upstream commit: `ce99d2e2224577945629312a74bfdf7044b21b36`
- В основе репозитория — исходные файлы `agent/` и `server/` из takt-speaker, которые перерабатываются под архитектуру из `PLAN.md`.
- Оригинальный текст лицензии и copyright сохранён в [LICENSE](LICENSE).

Проект не является официальным продолжением takt-speaker.

## Лицензия

MIT — см. [LICENSE](LICENSE).
