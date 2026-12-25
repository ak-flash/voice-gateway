# IPC-протокол v1 (voice-gateway ↔ giga-edge-host)

Транспорт: Unix domain socket (права 0660, владелец сервиса), без сетевого порта.
Каждое сообщение — фрейм:
```
type u8 (0x01 = JSON UTF-8, 0x02 = бинарный PCM) | length u32 BE | payload
```
Максимальный фрейм: JSON 64 КБ, PCM 64 КБ.

## Handshake
1. gateway → host: JSON `{"type":"hello","protocol":1,"role":"gateway"}`
2. host → gateway: JSON `{"type":"hello_ack","protocol":1,"capabilities":["asr","ha","tts","ipc"]}`.
Несовпадение `protocol` → `error` и закрытие.

## Сообщения gateway → host
| type | Поля | Описание |
|---|---|---|
| `audio_start` | `rate:16000`, `channels:1`, `format:"f32le"`, `tick_ms:50` | старт потока graph A |
| `audio_chunk` | `seq:u32`, `samples:800` + следующий бинарный фрейм (float32 LE, 3200 байт) | тик graph A |
| `audio_stop` | — | стоп потока |
| `text_request` | `id`, `text`, `input:"text"`, `follow_up?`, `cancel?`, `dialogue_reset?`, `gender?` | graph B (HA) |
| `tts_request` | `id`, `text`, `voice?"voice_2"` (также `"voice_1"`) | graph C |
| `cancel` | `id?` | отмена запроса/синтеза |
| `voice_played` | `epoch?` | факт окончания воспроизведения (в граф) |
| `dialogue_reset` | — | сброс сессии B |

## Сообщения host → gateway
| type | Поля | Описание |
|---|---|---|
| `query_text` | `text`, `session_id`, `wake?` | результат ASR graph A |
| `session_event` | `event:"STARTED"|"REPLY"|"ENDED"`, `session_id` | события сессии |
| `assistant_result` | `id`, `text`, `tool_called:bool`, `unknown_function:bool`, `latency_ms` | ответ graph B |
| `tts_start` | `id`, `sample_rate:24000`, `format:"f32le"` | начало синтеза |
| `tts_audio` | `id`, `samples`, `is_last:bool` + следующий бинарный фрейм (float32 LE) | чанк TTS |
| `tts_end` | `id` | завершение синтеза |
| `reply_text` | `id`, `text`, `source` | текст ответа для TTS/fallback |
| `error` | `code`, `message`, `id?` | ошибка |
| `heartbeat` | `server_ts_ms` | keepalive |

## Ошибки/таймауты
- Таймаут handshake 5 с; heartbeat/keepalive 10 с; `text_request`/`tts_request` — таймаут gateway
  (LLM 20 с, TTS 15 с), при превышении — `cancel` и текстовый fallback.
- Перезапуск host: gateway переподключается с backoff, `/ready` = false до handshake.
