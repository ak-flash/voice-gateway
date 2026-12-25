#!/usr/bin/env python3
"""Apply YAML overlay files onto a downloaded GigaEdge model tree.

Usage: python scripts/apply_overlay.py --models /path/to/model --overlay config/overlay
Overlay mapping:
  graph_a/offline_assistant.model.yaml -> offline_assistant/model/config.yaml
  graph_a/core.yaml                    -> core/config.yaml
  graph_b/function_calling.yaml        -> function_calling/model/config.yaml
  graph_c/tts.yaml                     -> tts/model/config.yaml
For graph B/C the overlay may contain a `runtime_root` section: it is merged
into a separate `runtime.yaml` next to config.yaml so giga-edge-host can load
the part as a standalone runtime (num_threads + MCP environment for graph B),
while graph A keeps using config.yaml unchanged.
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


RUNTIME_CONFIGS = {
    "graph_b/function_calling.yaml": "function_calling/model/runtime.yaml",
    "graph_c/tts.yaml": "tts/model/runtime.yaml",
}


class _QuotedDumper(yaml.SafeDumper):
    """Все строки — в двойных кавычках: многострочные шаблоны промптов с \\n иначе
    yaml.safe_dump пишет single-quoted block-скалярами, которые yaml-cpp (SDK) читает
    с лишними пробелами/переводами строк, ломая промпт graph B."""


def _represent_str(dumper: yaml.Dumper, data: str) -> yaml.ScalarNode:
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style='"')


_QuotedDumper.add_representer(str, _represent_str)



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
        node_patches = patch.pop("nodes_patch", None) if isinstance(patch, dict) else None
        runtime_patch = patch.pop("runtime_root", None) if isinstance(patch, dict) else None
        merged = deep_merge(base, patch)
        if isinstance(node_patches, dict) and isinstance(merged.get("nodes"), list):
            for node in merged["nodes"]:
                if not isinstance(node, dict):
                    continue
                p = node_patches.get(node.get("name"))
                if not isinstance(p, dict):
                    continue
                params = node.get("params")
                params = params if isinstance(params, dict) else {}
                # Не затирать настроенный current_room пустым значением из оверлея.
                if "current_room" in p and not p["current_room"] and params.get("current_room"):
                    p = {k: v for k, v in p.items() if k != "current_room"}
                node["params"] = deep_merge(params, p)
        merged = disable_debug_flags(merged)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(
            yaml.dump(merged, Dumper=_QuotedDumper, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        changed.append(rel_dst)
        if runtime_patch is not None:
            runtime_rel = RUNTIME_CONFIGS.get(rel_src)
            if runtime_rel:
                runtime_cfg = disable_debug_flags(deep_merge(merged, runtime_patch))
                runtime_dst = models_dir / runtime_rel
                runtime_dst.write_text(
                    yaml.dump(runtime_cfg, Dumper=_QuotedDumper, allow_unicode=True, sort_keys=False),
                    encoding="utf-8",
                )
                changed.append(runtime_rel)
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
