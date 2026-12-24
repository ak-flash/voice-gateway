# Лицензии GigaEdge SDK и моделей

Проверено 2026-12-24 по commit `2b6ffad3c4f07be7a1447f267c1e12009698c6eb`
(`https://github.com/salute-developers/giga-edge-sdk`).

## SDK
- `LICENSE`: MIT, Copyright (c) 2026 Giga.
- `NOTICE`: сторонние компоненты и их лицензии:
  - wav2letter++ — BSD-3-Clause (`giga_edge/modules/features/contrib/asr_features/LICENSE`);
  - librosa (Slaney mel port) — ISC;
  - OpenGrm Thrax — Apache-2.0;
  - KISS FFT — BSD-3-Clause (часть файлов Unlicense), собирается из upstream commit `3050076a`;
  - Eigen 3.4.90 — MPL-2.0, компилируется с `EIGEN_MPL2_ONLY` (LGPL-файлы не используются);
  - Catch2 2.13.10 — BSL-1.0 (только тесты);
  - yaml-cpp 0.6.3 — MIT (собирается зависимостями).
- Полный текст `NOTICE` входит в образ/поставку; при обновлении SDK — сверять diff `NOTICE`.

## Модели `ai-sage/GigaEdge-Models` (HF, ревизия в `models.lock`)
- `LICENSE.txt` — MIT.
- `tts/model/NOTICE` перечисляет отдельные лицензии данных/моделей TTS:
  - ruBert-base первый слой (bert.onnx) — Apache-2.0;
  - RUAccent (stress/homographs) — MIT;
  - Silero Stress (homographs.onnx) — MIT;
  - `yo.dict`, `morph.dict` — CC BY-SA 4.0 (включая OpenCorpora CC BY-SA 3.0, Wiktionary/Kaikki, Hunspell-ru_RU-Lebedev, FrequencyWords);
  - `english.dict` — CMUdict BSD-style + Wikidata CC0-1.0;
  - таблицы `*.tsv` — лицензия SDK;
  - модели голоса (`voice.json`, `question_rules.json`, `text_qf0/full_text/length_regulator/flow/decoder`,
    `pause_predictor`) — «on the terms the package is distributed under» (в NOTICE не указана явно MIT).
- **Вывод:** код SDK и модели ASR/spotter/EOU — MIT. Для TTS часть данных под CC BY-SA 4.0 (требует
  attribution/share-alike при распространении модификаций), формулировка для моделей голоса неоднозначна.
  До production необходимо получить подтверждение/юридическую проверку у авторов пакета; до этого
  допустимо локальное использование. Альтернатива при запрете — Silero/RHVoice за тем же контрактом TTS.

## Модель `ai-sage/GigaEdge-LLM` (HF, ревизия в `models.lock`)
- `LICENSE.txt` — MIT; `function_calling.gguf` 90 568 288 байт, sha256 в `models.lock`.
