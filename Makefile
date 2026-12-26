PYTHON ?= .venv/bin/python
MODELS ?= ./models
SOCKET ?= /tmp/voice-gateway.sock
COMPOSE ?= docker compose

.PHONY: dev test lint host host-cmake overlay compose-config clean \
	docker-build docker-up docker-up-prebuilt docker-down docker-ps docker-logs docker-health docker-debug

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
	WS_TOKEN=test $(COMPOSE) config -q
	WS_TOKEN=test $(COMPOSE) -f docker-compose.prebuilt.yml config -q

docker-build:
	WS_TOKEN=$${WS_TOKEN:-build} $(COMPOSE) build

docker-up:
	$(COMPOSE) up -d --build

docker-up-prebuilt:
	$(COMPOSE) -f docker-compose.prebuilt.yml --env-file .env up -d

docker-down:
	$(COMPOSE) down

docker-ps:
	$(COMPOSE) ps

docker-logs:
	$(COMPOSE) logs -f --tail=100

docker-health:
	@port=$$(sed -n 's/^HEALTH_PUBLISH_PORT=//p' .env 2>/dev/null | tail -1); \
	port=$${port:-8080}; \
	curl -fsS --noproxy '*' "http://127.0.0.1:$$port/health" | $(PYTHON) -m json.tool

docker-debug:
	@port=$$(sed -n 's/^HEALTH_PUBLISH_PORT=//p' .env 2>/dev/null | tail -1); \
	echo "http://127.0.0.1:$${port:-8080}/debug/ui"

clean:
	rm -rf build .pytest_cache
