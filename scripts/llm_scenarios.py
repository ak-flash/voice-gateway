#!/usr/bin/env python3
"""Приёмочные сценарии внешнего LLM: 10 общих, 10 некорректных, 10 таймаутов.

Без --base-url поднимает локальный mock OpenAI-сервер (scripts/mock_llm.py).
С --base-url проверяет реальный OpenAI-совместимый endpoint.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from mock_llm import create_server as create_mock_llm  # noqa: E402
from server.providers.llm import LlmError, OpenAiCompatibleProvider  # noqa: E402

GENERAL_QUERIES = [
    "почему небо синее",
    "сколько планет в солнечной системе",
    "кто написал войну и мир",
    "как работает фотосинтез",
    "что такое квантовая запутанность",
    "какая столица Австралии",
    "сколько будет 17 умножить на 23",
    "почему зимой холодно",
    "как приготовить омлет",
    "что такое чёрная дыра",
]

MALFORMED = [
    "malformed:bad_json",
    "malformed:empty",
    "malformed:no_choices",
    "malformed:choices_not_list",
    "malformed:item_not_dict",
    "malformed:bad_content",
    "malformed:null",
    "malformed:array",
    "malformed:truncated",
    "malformed:empty_body",
]


async def run(base_url: str, api_key: str, model: str, timeout_s: float, allow_insecure: bool) -> dict:
    common = dict(base_url=base_url, api_key=api_key, model=model, timeout_s=timeout_s,
                  max_retries=0, circuit_failures=100, allow_insecure_http=allow_insecure)
    results: dict = {"general": [], "malformed": [], "timeouts": []}

    provider = OpenAiCompatibleProvider(**common)
    for query in GENERAL_QUERIES:
        t0 = time.perf_counter()
        try:
            resp = await provider.chat([{"role": "user", "content": query}])
            results["general"].append({"query": query, "ok": bool(resp.text), "latency_ms": round((time.perf_counter()-t0)*1000, 1)})
        except Exception as exc:
            results["general"].append({"query": query, "ok": False, "error": type(exc).__name__})

    provider_bad = OpenAiCompatibleProvider(**{**common, "circuit_failures": 100})
    for scenario in MALFORMED:
        try:
            await provider_bad.chat([{"role": "user", "content": scenario}])
            results["malformed"].append({"scenario": scenario, "handled": False, "error": ""})
        except LlmError as exc:
            results["malformed"].append({"scenario": scenario, "handled": True, "error": str(exc)})
        except Exception as exc:
            results["malformed"].append({"scenario": scenario, "handled": False, "error": type(exc).__name__})

    for i in range(10):
        p = OpenAiCompatibleProvider(**{**common, "timeout_s": 0.12, "circuit_failures": 100})
        t0 = time.perf_counter()
        try:
            await p.chat([{"role": "user", "content": f"slow-{i}"}])
            results["timeouts"].append({"scenario": i, "timed_out": False})
        except LlmError as exc:
            results["timeouts"].append({
                "scenario": i,
                "timed_out": "таймаут" in str(exc),
                "error": str(exc),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
            })

    results["summary"] = {
        "general_ok": sum(1 for x in results["general"] if x["ok"]),
        "malformed_handled": sum(1 for x in results["malformed"] if x["handled"]),
        "timeouts_ok": sum(1 for x in results["timeouts"] if x["timed_out"]),
        "ok": (
            all(x["ok"] for x in results["general"])
            and all(x["handled"] for x in results["malformed"])
            and all(x["timed_out"] for x in results["timeouts"])
        ),
    }
    return results


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="")
    ap.add_argument("--api-key", default="mock-key")
    ap.add_argument("--model", default="mock-model")
    ap.add_argument("--timeout-s", type=float, default=20.0)
    ap.add_argument("--allow-insecure-http", action="store_true")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    server = None
    base_url = args.base_url
    if not base_url:
        server = create_mock_llm("127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base_url = f"http://127.0.0.1:{server.server_address[1]}/v1"
        args.allow_insecure_http = True
        args.timeout_s = min(args.timeout_s, 0.12) if args.timeout_s == 20.0 else args.timeout_s
    try:
        results = asyncio.run(run(base_url, args.api_key, args.model, args.timeout_s, args.allow_insecure_http))
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
    results["base_url"] = base_url
    results["mock"] = server is not None
    out = json.dumps(results, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(out, encoding="utf-8")
    print(out)
    return 0 if results["summary"]["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
