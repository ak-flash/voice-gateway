# Бенчмарк ASR/spotter

Статус GigaEdge ASR (GigaAM v4 int8 + spotter/EOU): **ожидает сборки GigaEdge host на `.30`** (этап 2).
Будет заполнено по `--wav`/потоку: WER, latency p50/p95, RTF, CPU/RAM, сравнение с `docs/slo.md`.

## Vosk baseline (подготовлено для сравнения)

Vosk добавлен как **тестовый/offline-baseline ASR**, не production-замена GigaAM v4:
- `server/providers/asr_vosk.py` — потоковый `VoskAsr` (PCM16 16 кГц моно), `transcribe_wav`,
  `filter_wake`, `word_error_rate`, `benchmark_wavs` (latency/RTF/WER при эталоне).
- `server/adapters/vosk_host.py` — `VoskHost` с тем же контрактом, что gateway↔host IPC, для
  сквозного локального прогона gateway без сборки GigaEdge SDK (`GIGAEDGE_HOST_MODE=vosk`).
  HA/TTS в этом режиме остаются mock-заглушками.
- `scripts/vosk_benchmark.py` — CLI для WAV-корпуса; `--json` для машинных метрик.

Установка модели (веса в git не коммитятся, `models/` в `.gitignore`):
```bash
.venv/bin/pip install -r server/requirements.txt
mkdir -p models
curl -L -o /tmp/vosk-model-small-ru-0.22.zip \
  https://alphacephei.com/vosk/models/vosk-model-small-ru-0.22.zip
unzip -q /tmp/vosk-model-small-ru-0.22.zip -d models/
```

Прогон бенчмарка (WAV 16 кГц моно PCM16; эталонная фраза — одноимённый `.txt` рядом с WAV):
```bash
.venv/bin/python scripts/vosk_benchmark.py \
  --model models/vosk-model-small-ru-0.22 --wav-dir tests/data --json
```

Сквозной режим gateway c Vosk (для тестовых фраз без wake word оставить `VOSK_WAKE_WORDS` пустым;
с wake word — например `VOSK_WAKE_WORDS="гига ёж"`):
```bash
GIGAEDGE_HOST_MODE=vosk VOSK_MODEL_DIR=./models/vosk-model-small-ru-0.22 \
  WS_TOKEN=test .venv/bin/python -m server.app
# затем: scripts/ws_test_client.py --token test --duration 5 (WAV/поток 50 мс)
```

### Фактические результаты

- 2026-12-24, рабочая станция (Python 3.13, `vosk==0.3.45`, `vosk-model-small-ru-0.22`):
  модель загружается, `scripts/vosk_benchmark.py --wav-dir tests/data` обрабатывает 4 синтетических
  WAV (silence/noise/tone) без ошибок; пустой текст ожидаем (речи в файлах нет);
  latency 0.24–0.46 с, RTF 0.13–0.46 (это не `.30` и не речевой корпус).
- Реальные речевые WAV и WER-сравнение Vosk vs GigaAM v4 на `tests/corpus/phrases.yaml` **не
  выполнялись** — нужны записи фраз и сборка GigaEdge host (задача 2.2.4).
