# WS-протокол v1 (колонка ↔ voice-gateway)

## Подключение
- URL: `ws://<host>:<port>/ws`.
- Auth: `Authorization: Bearer <WS_TOKEN>` или `?token=<WS_TOKEN>`; при неверном/отсутствующем токене —
  HTTP 401/403 до upgrade и до приёма кадров.
- Lease: одновременно допускается один клиент. Второй получает HTTP 409 Conflict. После закрытия/обрыва
  lease освобождается; gateway сохраняет состояние музыки/сессии между reconnect.
- `WS_TOKEN` обязателен (конфиг не стартует с пустым токеном, кроме явного dev-флага `ALLOW_INSECURE=1`).

## Текстовые сообщения
| Направление | type | Поля |
|---|---|---|
| C→S | `hello` | `protocol:1`, `device`, `rate:16000`, `channels`, `frame_ms:50`, `muted?` |
| S→C | `hello_ack` | `protocol:1`, `session_id`, `frame_ms:50`, `max_frame_bytes` |
| C→S | `heartbeat` | `seq`; S→C `heartbeat` `{server_ts_ms}` |
| C→S | `voice_played` | `epoch` — факт окончания проигрывания voice-буфера |
| C→S | `button` | `button:{name,state,code}` |
| C→S | `muted` | `muted:bool` |
| S→C | `clear_voice`, `clear_music` | — |
| S→C | `duck` | `target:0..1` |
| S→C | `volume` | `set` или `delta` |
| S→C | `led` | `state` |
| S→C | `error` | `code`, `message` |

Служебное (dev/тест): C→S `{"type":"text","text":"..."}` — подать текстовую команду в intent-router
без ASR (для тестов и текстового fallback); ответы дублируются текстовыми сообщениями `assistant_reply`,
`session_event`.

## Бинарные кадры
- v1 (агент): `magic 0x56 | version 0x01 | tag u8 | seq u32 BE | ts_ms u32 BE | payload`.
- legacy: `tag u8 | payload` (compat-приём; отключается `ws.compat_frames_40ms`).
- Теги: `0x01` MIC (1ch), `0x02` VOICE (24 кГц моно s16le), `0x03` MUSIC (48 кГц стерео s16le),
  `0x04` MIC_REF (3ch: mic0, mic1, ref, 16 кГц).
- Вход MIC 16 кГц моно s16le: 50 мс = 1600 байт (800 сэмплов); compat 40 мс = 1280 байт.
  MIC_REF: 50 мс = 4800 байт (800×3×2).
- Максимальный кадр: 64 КБ (входящий); превышение — закрытие с кодом 1009.
- Битая длина/неизвестный тег/версия — `error` + закрытие с кодом 1002.
- Каждый входящий кадр валидируется; в gateway подаётся ровно 800 сэмплов float32 на тик.
- Дрейф/переполнение ребуфера: при переполнении (≥ 200 мс) отбрасываются старейшие сэмплы
  (счётчик `rebuffer_overrun`), недобор (если тик запрошен, а данных нет) — вставка нулей
  (`rebuffer_underrun`).

## Heartbeat / reconnect
- Агент шлёт `heartbeat` каждые 10 с; сервер отвечает `heartbeat`. Отсутствие 30 с — разрыв.
- Reconnect: backoff 2, 4, 8, 15 с с jitter. После reconnect — новый `hello`, gateway выдаёт тот же
  `session_id` (по device) и продолжает сессию/музыку.
