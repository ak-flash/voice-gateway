# Сверка моделей GigaEdge (0.2.3)

Дата: 2026-12-25. Модели скачаны во временный каталог `/tmp/opencode/hf-models` (в git не коммитятся).

## Команды
```bash
.venv/bin/python -c 'from huggingface_hub import snapshot_download; ...'  # ai-sage/GigaEdge-Models и ai-sage/GigaEdge-LLM
.venv/bin/python scripts/gen_models_lock.py models.lock
.venv/bin/python scripts/verify_models.py --models /tmp/opencode/hf-models
.venv/bin/python scripts/apply_overlay.py --models /tmp/opencode/models-merged
```

## Результат сверки
- Скачано: `GigaEdge-Models` (74 файла, 518 МБ) и `GigaEdge-LLM` (13 файлов, 334 МБ), всего 88 файлов.
- `scripts/verify_models.py`: `files ok=88 bad=0 missing=0`, `meta parts ok=11 bad=0` — размеры и sha256
  (LFS) / git-blob sha1 совпали с `models.lock`; все части из `meta.json` (11 версий) присутствуют.
- В `models.lock` зафиксированы ревизии HF, размеры, sha256 и `lib_version` (8 конфигов):
  - `GigaEdge-Models`: core `1.34`, offline_assistant `1.33`, offline_assistant.tts_stub `1.32`, asr `1.20`,
    eou `1.19`, spotter `1.21`, tts `1.32`;
  - `GigaEdge-LLM`: function_calling `1.35`.
- Оверлей `config/overlay/` применён к объединённому дереву (`/tmp/opencode/models-merged`): graph A →
  `offline_assistant/model/config.yaml` + `core/config.yaml`, graph B → `function_calling/model/config.yaml`,
  graph C → `tts/model/config.yaml`; все вложенные `local_debug_enabled`/`debug_dump_prompt` принудительно
  выставлены в `false` (`scripts/apply_overlay.py`, тест `test_overlay_disables_nested_debug_flags`).
- Веса в репозиторий не добавлены (`models/` в `.gitignore`).
