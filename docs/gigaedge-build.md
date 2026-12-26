# Сборка GigaEdge SDK и окружение

## Требования
- Linux x86_64, CMake ≥ 3.24, GCC ≥ 11, git, python3, perl, make/ninja, ≥ 10 ГБ диска.
- Целевой хост `.30` (`docker-ubuntu`, LXC): Ryzen 5 4500U, 4 ядра, 16 ГБ RAM, Ubuntu 26.04,
  GCC/G++ 15.2.0, CMake 4.5.1 (`.venv/bin/cmake`).

## Проверка окружения `.30` (2026-12-25)
- `gcc`/`g++`: 15.2.0 — OK; `cmake`: 4.5.1 (`.venv/bin/cmake`); `node`: v24.10.0.
- `go`: в системе отсутствует; временно установлен Go 1.24.0 в `/tmp/opencode/go`: `go vet ./...`,
  `go test ./...` — OK, собраны `agent-amd64`/`agent-arm64` (`CGO_ENABLED=0`). Подключение к колонке не проверялось.
- `docker`: CLI и compose присутствуют; daemon доступен после добавления `paseo` в группу `docker`.
- Свободно на диске: ~52 ГБ — OK.

## Фактическая сборка SDK (`offline_assistant`, linux_x86_64) на `.30`
- 2026-12-25, 4 ядра/16 ГБ: суммарно ~42 мин (08:16–08:58 UTC) с двумя перезапусками
  `build_giga_edge.sh` после сбоев GCC 15 (см. обходы ниже) и первой сборкой с тестами;
  финальный проход — `--skip-tests`.
- Объём: `build_linux_x86_64` — 3.3 ГБ (из них `install` — 193 МБ, `giga_edge` — 127 МБ,
  154 статических/разделяемых библиотеки в `install/lib`).
- Fatal-ошибок нет; `install/lib` содержит onnxruntime, tflite, llama, curl, openssl, protobuf, jsoncpp, yaml-cpp.

## Проверка каркаса host без SDK
```bash
make host              # g++ — собирает stand-in IPC-сервер в build/giga-edge-host
make host-cmake        # CMake (на .30 / в CI)
.venv/bin/python -m pytest server/tests/test_host_bin.py -q
```
Stand-in реализует IPC v1 и эмулирует графы A/B/C; полезен для разработки gateway/агента без моделей.

## Сборка SDK, демо и host
```bash
git clone https://github.com/salute-developers/giga-edge-sdk.git
cd giga-edge-sdk && git checkout 2b6ffad3c4f07be7a1447f267c1e12009698c6eb
PATH=/path/to/venv/bin:$PATH ./tools/scripts/build_giga_edge.sh \
  --target-os linux_x86_64 --preset offline_assistant
```
Модели (раскладка: общий каталог для обоих репозиториев + `meta.json` из
`example/offline_assistant/model/meta.json`):
```bash
M=/path/to/models
hf download ai-sage/GigaEdge-Models --include "*/*" --local-dir $M
hf download ai-sage/GigaEdge-LLM --include "*/*" --local-dir $M
cp example/offline_assistant/model/meta.json $M/
python scripts/apply_overlay.py --models $M
```
Демо без микрофона (virtual_house — виртуальный HA на `http://127.0.0.1:8124`):
```bash
cmake -S example/offline_assistant -B build/offline_assistant -DCMAKE_BUILD_TYPE=Release \
  -DGIGA_EDGE_DEPS_BUILD=$PWD/build_linux_x86_64 -DCMAKE_POLICY_VERSION_MINIMUM=3.5
cmake --build build/offline_assistant -j --target offline_assistant_demo
example/offline_assistant/virtual_house/run.sh $M     # веб-страница: http://127.0.0.1:8124/
```
Host с реальным движком:
```bash
cmake -S giga-edge-host -B build/host-sdk -DCMAKE_BUILD_TYPE=Release \
  -DGIGAEDGE_USE_SDK=ON -DGIGAEDGE_SDK_DIR=/path/to/giga-edge-sdk \
  -DCMAKE_POLICY_VERSION_MINIMUM=3.5
cmake --build build/host-sdk -j
GIGA_EDGE_HA_TOKEN=... ./build/host-sdk/giga-edge-host --sdk --models $M \
  --ha-url http://<host>:8123/api/mcp/assist --socket /run/voice-gateway/gigaedge.sock
```

`scripts/apply_overlay.py` для graph B/C пишет `function_calling/model/runtime.yaml` и
`tts/model/runtime.yaml` — самостоятельные runtime root-конфиги с `num_threads` (2 и 1) и
MCP-окружением для graph B. Это нужно, потому что `RuntimeManager` для отдельных графов B/C
создаётся как отдельный runtime (`CorePart` с `runtime.yaml`), а не из part-версий `meta.json`;
исходные `config.yaml` (их использует graph A в составе core) при этом не меняются.
Повторный `apply_overlay.py` сохраняет `current_room` и выключает отладку в обоих файлах.

Проверено 2026-12-25 на `.30`: host-sdk собран (`EXIT=0`), `--version` → `0.1.0-sdk`;
с `virtual_house` и `/tmp/opencode/host-model` (graph A — FC/TTS stub, B/C — реальные) проходит
интеграционный тест: `hello_ack.capabilities` содержит `sdk`, `text_request` «включи свет в спальне»
→ `assistant_result` «Включил свет в спальне.» (`tool_called=true`) и `on_off=true` в сцене,
`tts_request` → `tts_start`/8×`tts_audio`+binary (206–208 КБ, 24 кГц f32le)/`tts_end`;
40×50 мс аудио → `session_event REPLY`; дочерних `arecord` нет. Замеры производительности и A/B
голосов — `docs/perf.md`; WER/EOU/ASR — `docs/asr-benchmark.md` и `docs/acceptance.md`.

Docker-образ `giga-edge-host/Dockerfile` — multi-stage сборка с SDK (GCC 13/Ubuntu 24.04) и
`--sdk --models /models`; Compose передаёт `--ha-url` и `GIGA_EDGE_HA_TOKEN`. Проверено 2026-12-26
на `.30`: образы `gateway` (691 МБ) и `giga-edge-host` (143 МБ) собраны, `--version` → `0.1.0-sdk`,
полный стек с `models/` ro и `virtual_house` проходит IPC/HA/TTS. В stage SDK нужен `curl` (добавлен
в Dockerfile). Порядок сборки и запуска (Compose, готовые образы, Dockge/Portainer) — `deploy/README.md`.
Сборка под GCC 15 требует точечных обходов:
- в `build_linux_x86_64/dependencies/onnxruntime-prefix/src/onnxruntime-build/**/flags.make`
  заменить `-Werror` на `-Werror -Wno-error` (dangling-pointer в `allocation_planner.cc:1504`);
- в `downloads/yaml-cpp/src/emitterutils.cpp` добавить `#include <cstdint>`;
- в `giga_edge/modules/tts/src/interpreter/backends/vits/text/latin.cpp` добавить `#include <algorithm>`
  (`std::any_of`);
- для сборки только библиотек передавать `--skip-tests` (иначе собираются и тесты SDK).
