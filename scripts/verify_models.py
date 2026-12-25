#!/usr/bin/env python3
"""Сверка скачанных моделей GigaEdge с models.lock и meta.json.

Usage: python scripts/verify_models.py --models /path/to/models
Поддерживает как объединённый каталог (hf download ... --local-dir models),
так и раскладку с подкаталогами GigaEdge-Models/ и GigaEdge-LLM/.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

REPO_DIRS = {"ai-sage/GigaEdge-Models": "GigaEdge-Models", "ai-sage/GigaEdge-LLM": "GigaEdge-LLM"}


def load_lock(path: Path):
    entries, lib_versions = [], []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        if line.startswith("# lib_version "):
            lib_versions.append(line[len("# lib_version "):].split())
            continue
        if line.startswith("#"):
            continue
        repo, rev, kind_path, size, sha = line.split()
        kind, rel = kind_path.split(":", 1)
        entries.append((repo, rev, kind, rel, int(size), sha))
    return entries, lib_versions


def resolve_file(models: Path, repo: str, rel: str) -> Path | None:
    candidates = [models / REPO_DIRS.get(repo, repo.split("/")[-1]) / rel, models / rel]
    for c in candidates:
        if c.is_file():
            return c
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", required=True, type=Path)
    ap.add_argument("--lock", default=Path("models.lock"), type=Path)
    args = ap.parse_args()
    entries, lib_versions = load_lock(args.lock)
    ok = bad = missing = 0
    for repo, _rev, kind, rel, size, sha in entries:
        f = resolve_file(args.models, repo, rel)
        if f is None:
            print(f"MISSING {repo} {rel}")
            missing += 1
            continue
        data = f.read_bytes()
        if len(data) != size:
            print(f"SIZE {repo} {rel}: {len(data)} != {size}")
            bad += 1
            continue
        if kind == "lfs":
            got = hashlib.sha256(data).hexdigest()
        else:
            got = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        if got != sha:
            print(f"SHA {repo} {rel}: {got[:12]} != {sha[:12]}")
            bad += 1
        else:
            ok += 1

    meta_ok = meta_bad = 0
    roots = [args.models]
    for dirname in REPO_DIRS.values():
        sub = args.models / dirname
        if sub.is_dir():
            roots = [sub]
            break
    seen_meta = set()
    for root in roots:
        for meta in sorted(root.glob("**/meta.json")):
            meta = meta.resolve()
            if meta in seen_meta:
                continue
            seen_meta.add(meta)
            try:
                data = json.loads(meta.read_text(encoding="utf-8"))
            except Exception as exc:
                print(f"META_JSON {meta}: {exc}")
                meta_bad += 1
                continue
            for version, filename in (data.get("versions") or {}).items():
                candidates = [meta.parent / "model" / filename, meta.parent / filename]
                if any(t.is_file() for t in candidates):
                    meta_ok += 1
                else:
                    print(f"META_MISSING {meta.relative_to(args.models)} {version} -> {filename}")
                    meta_bad += 1

    print(f"files ok={ok} bad={bad} missing={missing}")
    print(f"meta parts ok={meta_ok} bad={meta_bad}")
    for repo, path, version in lib_versions:
        print(f"lib_version {repo} {path} = {version}")
    return 0 if (bad == 0 and missing == 0 and meta_bad == 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())
