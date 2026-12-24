#!/usr/bin/env python3
"""Лёгкий mock Home Assistant (REST /api/ + MCP /api/mcp/assist) для тестов.

Полный `virtual_house` из GigaEdge SDK лежит в
`example/offline_assistant/virtual_house/house.py` и используется для демо;
этот скрипт покрывает проверки gateway/тестов без Docker и Node.js.
Запуск: python scripts/mock_ha.py --host 127.0.0.1 --port 8124
"""
from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

HA_VERSION = "2026.9.0"

TOOLS = [
    {
        "name": "HassTurnOn",
        "description": "Turn on a device or entity",
        "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}},
    },
    {
        "name": "HassTurnOff",
        "description": "Turn off a device or entity",
        "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}},
    },
    {
        "name": "GetLiveContext",
        "description": "Get current state of entities",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


class MockHaState:
    def __init__(self) -> None:
        self.states: dict[str, str] = {"light.bedroom": "off", "lock.front_door": "locked"}
        self.calls: list[dict[str, Any]] = []


class MockHaHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    state = MockHaState()
    token = ""

    def log_message(self, fmt, *args):
        return

    def _send(self, status: int, obj: Any):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        if not self.token:
            return True
        return self.headers.get("Authorization", "") == f"Bearer {self.token}"

    def do_GET(self):
        if not self._authorized():
            self._send(401, {"message": "Unauthorized"})
            return
        if self.path.rstrip("/") == "/api":
            self._send(200, {"message": "API running.", "version": HA_VERSION})
        elif self.path.rstrip("/") == "/api/states":
            self._send(200, [
                {"entity_id": k, "state": v, "attributes": {"friendly_name": k}} for k, v in self.state.states.items()
            ])
        else:
            self._send(404, {"message": "not found"})

    def do_POST(self):
        if not self._authorized():
            self._send(401, {"message": "Unauthorized"})
            return
        if self.path.rstrip("/") != "/api/mcp/assist":
            self._send(404, {"message": "not found"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        req = json.loads(self.rfile.read(length) or b"{}")
        method = req.get("method")
        rid = req.get("id", 1)
        if method == "initialize":
            result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                      "serverInfo": {"name": "mock-ha", "version": HA_VERSION}}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            params = req.get("params") or {}
            name = params.get("name", "")
            args = params.get("arguments") or {}
            self.state.calls.append({"name": name, "arguments": args})
            text = self._call_tool(name, args)
            result = {"content": [{"type": "text", "text": text}], "isError": False}
        else:
            self._send(200, {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "Method not found"}})
            return
        self._send(200, {"jsonrpc": "2.0", "id": rid, "result": result})

    def _call_tool(self, name: str, args: dict[str, Any]) -> str:
        target = str(args.get("name") or "").lower()
        entity = "light.bedroom" if ("свет" in target or "light" in target or "спальн" in target) else None
        if name == "HassTurnOn" and entity:
            self.state.states[entity] = "on"
            return f"Включил {entity}"
        if name == "HassTurnOff" and entity:
            self.state.states[entity] = "off"
            return f"Выключил {entity}"
        if name == "HassTurnOn" and "замок" in target:
            self.state.states["lock.front_door"] = "unlocked"
            return "Замок открыт"
        if name == "GetLiveContext":
            return "; ".join(f"{k}={v}" for k, v in self.state.states.items())
        return f"Неизвестная команда: {name} {args}"


def create_server(host: str = "127.0.0.1", port: int = 0, token: str = "") -> ThreadingHTTPServer:
    handler = type("ConfiguredMockHaHandler", (MockHaHandler,), {"state": MockHaState(), "token": token})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8124)
    ap.add_argument("--token", default="")
    args = ap.parse_args()
    server = create_server(args.host, args.port, args.token)
    print(f"mock HA: http://{args.host}:{server.server_address[1]}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
