#!/usr/bin/env python3
"""Локальный mock OpenAI-совместимого LLM для тестов и демо.

Поддерживает /v1/chat/completions (обычный и SSE), сценарии fail/slow/malformed:*.
Запуск: python scripts/mock_llm.py --host 127.0.0.1 --port 9000
"""
from __future__ import annotations

import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MALFORMED_BODIES = {
    "malformed:bad_json": "not json",
    "malformed:empty": json.dumps({"choices": [{"message": {"content": ""}}]}),
    "malformed:no_choices": json.dumps({}),
    "malformed:choices_not_list": json.dumps({"choices": "oops"}),
    "malformed:item_not_dict": json.dumps({"choices": ["oops"]}),
    "malformed:bad_content": json.dumps({"choices": [{"message": {"content": 123}}]}),
    "malformed:null": "null",
    "malformed:array": "[]",
    "malformed:truncated": '{"choices": [{"message": {"content": ',
    "malformed:empty_body": "",
}


class MockLlmHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # тихо
        return

    def _send(self, status: int, body: bytes, content_type: str = "application/json"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path.rstrip("/") != "/v1/chat/completions":
            self._send(404, b'{"error":"not found"}')
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._send(400, b'{"error":"bad request"}')
            return
        messages = body.get("messages") or []
        last = str((messages[-1] if messages else {}).get("content", ""))
        if last == "fail":
            self._send(500, b'{"error":"mock failure"}')
            return
        if last.startswith("slow"):
            time.sleep(0.6)
        if last in MALFORMED_BODIES:
            raw = MALFORMED_BODIES[last].encode("utf-8")
            self._send(200, raw)
            return
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            for part in ("Ответ: ", last):
                chunk = {"choices": [{"delta": {"content": part}}]}
                self.wfile.write(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode("utf-8"))
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            self.close_connection = True
            return
        payload = {
            "choices": [{"message": {"content": f"Ответ: {last}"}}],
            "usage": {"total_tokens": max(1, len(last.split()))},
        }
        self._send(200, json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def create_server(host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), MockLlmHandler)
    server.daemon_threads = True
    return server


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9000)
    args = ap.parse_args()
    server = create_server(args.host, args.port)
    print(f"mock LLM: http://{args.host}:{server.server_address[1]}/v1", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
