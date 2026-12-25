#!/usr/bin/env python3
"""Apply YAML overlay files onto a downloaded GigaEdge model tree.

Usage: python scripts/apply_overlay.py --models /path/to/model --overlay config/overlay
Overlay mapping:
  graph_a/offline_assistant.model.yaml -> offline_assistant/model/config.yaml
  graph_a/core.yaml                    -> core/config.yaml
  graph_b/function_calling.yaml        -> function_calling/model/config.yaml
  graph_c/tts.yaml                     -> tts/model/config.yaml
Only keys present in the overlay are replaced (deep merge); unknown base files
are created. Run after every `hf download`.
"""
from __future__ import annotations

import argparse
import copy
from pathlib import Path
import yaml

MAP = {
    "graph_a/offline_assistant.model.yaml": "offline_assistant/model/config.yaml",
    "graph_a/core.yaml": "core/config.yaml",
    "graph_b/function_calling.yaml": "function_calling/model/config.yaml",
    "graph_c/tts.yaml": "tts/model/config.yaml",
}


def deep_merge(base, patch):
    if isinstance(base, dict) and isinstance(patch, dict):
        out = copy.deepcopy(base)
        for k, v in patch.items():
            out[k] = deep_merge(out.get(k), v)
        return out
    return copy.deepcopy(patch)


_DEBUG_FLAGS = ("local_debug_enabled", "debug_dump_prompt")


def disable_debug_flags(obj):
    """Рекурсивно выключает отладочные флаги во всех узлах конфига."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in _DEBUG_FLAGS:
                out[k] = False
            else:
                out[k] = disable_debug_flags(v)
        return out
    if isinstance(obj, list):
        return [disable_debug_flags(v) for v in obj]
    return obj


def apply_overlay(models_dir: Path, overlay_dir: Path) -> list[str]:
    changed: list[str] = []
    for rel_src, rel_dst in MAP.items():
        src = overlay_dir / rel_src
        if not src.is_file():
            continue
        dst = models_dir / rel_dst
        patch = yaml.safe_load(src.read_text(encoding="utf-8")) or {}
        base = {}
        if dst.is_file():
            base = yaml.safe_load(dst.read_text(encoding="utf-8")) or {}
        merged = deep_merge(base, patch)
        # Не затирать настроенный current_room пустым значением из оверлея при обновлении моделей.
        patch_room = (patch.get("ha_catalog") or {}).get("current_room") if isinstance(patch, dict) else None
        base_room = ((base.get("ha_catalog") or {}).get("current_room") if isinstance(base, dict) else None)
        if not patch_room and base_room and isinstance(merged.get("ha_catalog"), dict):
            merged["ha_catalog"]["current_room"] = base_room
        merged = disable_debug_flags(merged)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(yaml.safe_dump(merged, allow_unicode=True, sort_keys=False), encoding="utf-8")
        changed.append(rel_dst)
    # graph A must not run LLM/MCP: copy stub filename into overlay if present.
    return changed


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", required=True, type=Path)
    ap.add_argument("--overlay", default=Path("config/overlay"), type=Path)
    args = ap.parse_args()
    for p in apply_overlay(args.models, args.overlay):
        print(f"patched {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
