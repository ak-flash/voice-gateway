# Протокол агента колонки (takt-speaker → voice-gateway v1)

Источник: `agent/main.go`, `agent/audio.go` (upstream takt-speaker `ce99d2e2`).

## Захват и воспроизведение
- Захват: `parecord -d mics_loopback --rate=16000 --channels=3 --format=s16le --raw
  --channel-map=aux0,aux1,aux2` (mic0, mic1, ref) или 1 канал; кадр **50 мс** = 800 сэмплов/канал
  (1600 байт mono, 4800 байт 3ch). Compat-режим принимает старые 40 мс (1280/3840 байт).
- Воспроизведение голоса: `pacat --playback --device=master --rate=24000 --channels=1 --format=s16le`,
  prebuf 200 мс; музыка: 48000 Гц стерео s16le, ducking 180 мс.
- Кнопки/LED в MVP не блокируют поток и по умолчанию выключены: `--buttons` и `--led` включают их явно.
- `voice_played`: после опустошения voice-буфера агент шлёт `{"type":"voice_played","epoch":N}`.

## WebSocket v1
См. `docs/protocols/ws-v1.md`. Кратко:
- URL `ws://<host>:8765/ws`, auth `?token=` или `Authorization: Bearer <WS_TOKEN>`.
- `hello` (JSON) с `protocol: 1`, `device`, `rate`, `channels`, `frame_ms: 50`.
- Бинарный кадр v1: `0x56 ('V') | version=0x01 | tag | seq u32 BE | ts_ms u32 BE | payload`.
  Теги: `0x01` MIC, `0x02` VOICE, `0x03` MUSIC, `0x04` MIC_REF.
- Legacy-кадр без заголовка: `[tag][pcm]` — поддерживается gateway (compat).
- Сервер → клиент: бинарные `[tag][pcm]` (voice/music), JSON `clear_voice`, `clear_music`, `duck`,
  `volume`, `led`, `mute_mic`, `heartbeat`, `hello_ack`, `error`.

## Поведение
- Reconnect с backoff (2 с → экспоненциально до 15 с); heartbeat каждые 10 с, сервер отвечает.
- Один активный клиент (lease): второй получает HTTP 409; reconnect после обрыва освобождает lease.
- При разрыве агент очищает voice/music буферы; gateway сохраняет состояние музыки.
