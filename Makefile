PYTHON ?= .venv/bin/python
MODELS ?= ./models
SOCKET ?= /tmp/voice-gateway.sock

.PHONY: dev test lint host host-cmake overlay compose-config clean

dev:
	$(PYTHON) -m server.app

test:
	$(PYTHON) -m pytest server/tests -q

lint:
	$(PYTHON) -m compileall -q server scripts

host:
	mkdir -p build
	g++ -std=c++17 -O2 -Wall -Wextra -Wpedantic -o build/giga-edge-host giga-edge-host/src/main.cpp

host-cmake:
	cmake -S giga-edge-host -B build/host -DCMAKE_BUILD_TYPE=Release
	cmake --build build/host -j

overlay:
	$(PYTHON) scripts/apply_overlay.py --models $(MODELS)

compose-config:
	WS_TOKEN=test docker compose config -q

clean:
	rm -rf build .pytest_cache
