# Бенчмарк ASR/spotter

Статус GigaEdge ASR (GigaAM v4 int8 + spotter/EOU): **выполнен на `.30` на синтетическом речевом
корпусе** (2026-12-25). Реальные записи человеческой речи не использовались; см. ограничения ниже.

## GigaEdge graph A на `.30` (Ryzen 5 4500U, `nproc=4`, 16 ГБ RAM)

Методика:
- 15 фраз из `tests/corpus/phrases.yaml` (7 HA, 4 музыкальных, 4 общих вопроса) с wake word:
  «Гига Ёж, <фраза>.» синтезированы GigaEdge TTS (`voice_2`, 24 кГц), пересэмплированы в 16 кГц
  моно PCM16; к WAV добавлены 0.5 с тишины в начале и 2 с в конце.
- WAV подавались через `build/host-sdk/giga-edge-host --sdk --models /tmp/opencode/host-model`
  (реальные graph A spotter/asr/eou, graph B/C загружены) по IPC: 50 мс тики (800 сэмплов) в
  реальном темпе; фиксировались `session_event STARTED` (wake) и `query_text` (ASR/EOU).
- Нормализация WER: lower, `ё→е`, пунктуация → пробел, пробелы collapse. Эталон — фраза без wake word.

Результаты:
| Метрика | Значение |
|---|---|
| Wake word (STARTED) | **15/15** |
| Распознано (`query_text`) | **15/15** |
| WER (avg / max) | **0.011 / 0.167** (единственное расхождение: «50 процентов» → «50%») |
| Latency конец речи → `query_text` (EOU+ASR) | **p50 1033 мс, p95 1205 мс, max 1252 мс** |
| RSS / HWM host-sdk (A+B+C) | **743 МБ / 743 МБ**, 25 потоков |
| CPU за фазы распознавания | 32.7 с CPU / 114.3 с wall = **28.6% одного ядра в среднем** (с паузами на тишину) |

Проверка `--wav` на демо (`offline_assistant_demo --mute --wav`, модель `/tmp/opencode/demo-model-real`,
`virtual_house` на `:8124`): WAV `00.wav` («Гига Ёж, включи свет в спальне.») →
`>> request: включи свет в спальне.` → `>> answer: Включил свет в спальне.` → `>> sound: 219 ms after
the answer`; в `virtual_house` `Свет в спальне` `on_off=true`.

Сверка с SLO (`docs/slo.md`):
- EOU после окончания речи: p50 1.03 с ≤ 1.2 с, p95 1.21 с ≤ 1.8 с — **в цели** (в метрику входит
  EOU+ASR и 50-мс тик/IPC; «конец фразы» определяется самим EOU).
- WER ≤ 12% на чистой речи — **1.1%** на синтетическом корпусе; на записях живого голоса не проверялось.
- ASR latency p50 ≤ 0.8 с / p95 ≤ 1.5 с — внутренние таймстампы ASR отдельно не снимались;
  измеренная сумма EOU+ASR 1.03/1.21 с укладывается в p95, но p50 0.8 с для «чистого» ASR не подтверждён.

## Ложные срабатывания spotter на музыке (2.2.7)

`scripts/spotter_music_test.py` (2026-12-25, `.30`): 600 с потока SomaFM Groove Salad,
16 кГц моно s16le, поданы в `host-sdk --sdk` тиками 50 мс; wake word в аудио отсутствует.
Результат: **0 `STARTED`, 0 `query_text` за 10 минут**; после прогона положительный контроль
(«Гига Ёж, включи свет в спальне.») дал 1 `STARTED`/1 `query_text`, то есть тракт жив.
Порог spotter/ducking не менялись. Ограничение: источник-уровневый тест, без акустического эха
колонки и без реального микрофона; для 2.2.6 нужен прогон с AEC на железе.

## Сравнение с Vosk baseline

`scripts/vosk_benchmark.py --model /tmp/opencode/vosk/vosk-model-small-ru-0.22 --wav-dir
/tmp/opencode/asr-corpus --json` на тех же 15 WAV (эталон в `.txt` — полная фраза с wake word):
- 15/15 ok; **WER avg 0.14** (raw, с wake word; ошибки: «пятьдесят» vs «50», «закроешь торов
  спальня», «почему не босини», «двадцать пять и умножить на четыре», «не 50 процентов»);
- latency p50 931 мс, RTF avg 0.189 — это офлайн-обработка всего 4–6-секундного файла целиком,
  а не задержка потокового ответа после конца речи, поэтому с GigaAM latency напрямую не сравнивать;
- после `VoskAsr.filter_wake(wake_words=["гига ёж"])` wake word распознан в 15/15, но WER команд
  хуже (avg 0.204) из-за путаницы слов/чисел.

**Вывод:** GigaAM v4 + spotter/EOU на чистой синтетической речи существенно точнее Vosk baseline
(1.1% против 14–20% WER) и укладывается в EOU-цель; для окончательного подтверждения SLO нужны
записи живых дикторов и отдельный замер внутренней ASR-latency (остаётся внешним долгом приёмки).

## Ограничения
- Корпус синтезирован TTS: нет шума, эха, акцентов, детских/пожилых голосов и реального микрофона.
- Хост включает graph B (GigaEdge-LLM) и C (TTS), поэтому RSS 743 МБ — это весь процесс, а не
  только graph A; для оценки только graph A нужен отдельный стенд.
- Прогон EOU/тишины/шума/обрыва — `docs/acceptance.md` (2.2.5).

## Vosk baseline (установка и CLI)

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

### Ранние результаты Vosk (2026-12-24)
- Рабочая станция (Python 3.13, `vosk==0.3.45`, `vosk-model-small-ru-0.22`):
  модель загружается, `scripts/vosk_benchmark.py --wav-dir tests/data` обрабатывает 4 синтетических
  WAV (silence/noise/tone) без ошибок; пустой текст ожидаем (речи в файлах нет);
  latency 0.24–0.46 с, RTF 0.13–0.46.
