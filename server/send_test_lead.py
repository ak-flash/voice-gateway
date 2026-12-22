"""Send a local test lead to the speaker webhook (http://127.0.0.1:8765/webhook/takt-lead)."""

from __future__ import annotations

import argparse
import json
import os
import urllib.request
from pathlib import Path


def _read_secret(env_path: Path) -> str:
    if os.environ.get("TAKT_WEBHOOK_SECRET"):
        return os.environ["TAKT_WEBHOOK_SECRET"].strip()
    if not env_path.is_file():
        return ""
    for line in env_path.read_text(encoding="utf-8-sig").splitlines():
        raw = line.strip()
        if raw.startswith("TAKT_WEBHOOK_SECRET="):
            return raw.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description="Send a test Takt Studio lead to the local AI speaker.")
    parser.add_argument("--source", default="taktlab.ru", help="Lead source")
    parser.add_argument("--name", default="Алексей", help="Optional client name")
    parser.add_argument("--task", default="Нужен Telegram-бот и интеграция с amoCRM под ключ", help="Task text")
    parser.add_argument("--contact", default="+79990001122", help="Client contact (hidden from speaker voice)")
    parser.add_argument("--note", default="Бюджет до 60 тысяч, запуск на этой неделе", help="Optional note")
    parser.add_argument("--url", default="http://127.0.0.1:8765/webhook/takt-lead", help="Webhook URL")
    args = parser.parse_args()

    payload = json.dumps(
        {
            "source": args.source,
            "name": args.name,
            "task": args.task,
            "contact": args.contact,
            "note": args.note,
        },
        ensure_ascii=False,
    ).encode("utf-8")

    headers = {"Content-Type": "application/json"}
    secret = _read_secret(Path(__file__).with_name(".env"))
    if secret:
        headers["X-Takt-Secret"] = secret

    req = urllib.request.Request(args.url, data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=10.0) as resp:
        print(resp.status, resp.read().decode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
