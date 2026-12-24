# Сборка GigaEdge SDK и окружение

## Требования
- Linux x86_64, CMake ≥ 3.26, GCC ≥ 11, git, python3, perl, make/ninja, ≥ 10 ГБ диска.
- Целевой хост `.30`: DockerUbuntu-VM, 4 ядра Ryzen 4500U, 16 ГБ RAM (SSH с текущего узла недоступен,
  сборка SDK не выполнялась).

## Проверка локального окружения (рабочая станция разработки)
- `gcc`/`g++`: 15.2.0 — OK (≥ 11); `g++` собирает `giga-edge-host` stand-in.
- `cmake`: отсутствует — установить или собирать в контейнере на `.30`.
- `go`: в системе отсутствует; временно установлен Go 1.24.0 в `/tmp/opencode/go`: `go vet ./...`,
  `go test ./...` — OK, собраны `agent-amd64`/`agent-arm64` (`CGO_ENABLED=0`). Подключение к колонке не проверялось.
- `docker`: CLI и плагин compose присутствуют (`docker compose config` — OK), daemon недоступен.
- Свободно на диске: ~52 ГБ — OK.

## Проверка каркаса host без SDK
```bash
make host              # g++ — собирает stand-in IPC-сервер в build/giga-edge-host
make host-cmake        # CMake (на .30 / в CI)
.venv/bin/python -m pytest server/tests/test_host_bin.py -q
```
Stand-in реализует IPC v1 и эмулирует графы A/B/C; полезен для разработки gateway/агента без моделей.

## План сборки на `.30`
```bash
git clone https://github.com/salute-developers/giga-edge-sdk.git
cd giga-edge-sdk && git checkout 2b6ffad3c4f07be7a1447f267c1e12009698c6eb
./tools/scripts/build_giga_edge.sh --target-os linux_x86_64 --preset offline_assistant
cmake -S giga-edge-host -B build/host -DCMAKE_BUILD_TYPE=Release \
  -DGIGA_EDGE_SDK=/path/to/giga-edge-sdk -DGIGAEDGE_USE_SDK=ON
cmake --build build/host -j
```
Модели: `hf download ai-sage/GigaEdge-Models --local-dir models` и
`hf download ai-sage/GigaEdge-LLM --local-dir models`, затем
`python scripts/apply_overlay.py --models models`. Ожидаемое время первой сборки зависимостей ~30 мин.
Реальный движок host (загрузка моделей/графы) подключается по `giga-edge-host/README.md`; время/размер
сборки — заполнить после сборки на `.30`.
