from pathlib import Path

import yaml

from scripts.apply_overlay import apply_overlay, deep_merge

OVERLAY = Path("config/overlay")


def test_deep_merge_keeps_base_keys():
    base = {"a": 1, "nested": {"x": 1, "y": 2}}
    patch = {"nested": {"y": 3, "z": 4}, "b": 2}
    out = deep_merge(base, patch)
    assert out == {"a": 1, "b": 2, "nested": {"x": 1, "y": 3, "z": 4}}
    assert base["nested"]["y"] == 2


def test_apply_overlay(tmp_path):
    models = tmp_path / "model"
    (models / "core").mkdir(parents=True)
    (models / "core/config.yaml").write_text(
        "keep: 1\nlocal_debug_enabled: true\ndebug_dump_prompt: true\n", encoding="utf-8"
    )
    (models / "offline_assistant/model").mkdir(parents=True)
    (models / "offline_assistant/model/config.yaml").write_text(
        "keep_me: 42\n"
        "default_submodels:\n"
        "  function_calling: offline_assistant.function_calling_stub\n"
        "features:\n"
        "  - feature_ids: [offline_assistant]\n"
        "    submodel_id: function_calling\n"
        "    submodel_version: function_calling\n",
        encoding="utf-8",
    )
    fc = models / "function_calling/model"
    fc.mkdir(parents=True)
    (fc / "config.yaml").write_text(
        "nodes:\n"
        "  - name: ha_catalog\n"
        "    params:\n"
        "      current_room: \"Гостиная\"\n"
        "      refresh_interval_ms: 1000\n"
        "      keep: 1\n"
        "  - name: other\n"
        "    params:\n"
        "      keep: 2\n",
        encoding="utf-8",
    )
    changed = apply_overlay(models, OVERLAY)
    assert "core/config.yaml" in changed
    core = yaml.safe_load((models / "core/config.yaml").read_text(encoding="utf-8"))
    assert core["keep"] == 1
    assert core["local_debug_enabled"] is False
    assert core["debug_dump_prompt"] is False
    graph_a = yaml.safe_load((models / "offline_assistant/model/config.yaml").read_text(encoding="utf-8"))
    assert graph_a["keep_me"] == 42
    assert graph_a["default_submodels"]["function_calling"] == "offline_assistant.function_calling_stub"
    feature_slots = [f["submodel_id"] for f in graph_a["features"]]
    assert "function_calling" not in feature_slots
    assert "asr" in feature_slots and "eou" in feature_slots
    fc_cfg = yaml.safe_load((fc / "config.yaml").read_text(encoding="utf-8"))
    nodes = {n["name"]: n for n in fc_cfg["nodes"]}
    assert nodes["ha_catalog"]["params"]["refresh_interval_ms"] == 60000
    assert nodes["ha_catalog"]["params"]["current_room"] == "Гостиная"
    assert nodes["ha_catalog"]["params"]["keep"] == 1
    assert nodes["other"]["params"]["keep"] == 2
    assert fc_cfg["local_debug_enabled"] is False


def test_overlay_update_keeps_current_room_and_flags(tmp_path):
    models = tmp_path / "model"
    fc = models / "function_calling/model"
    fc.mkdir(parents=True)
    (fc / "config.yaml").write_text(
        "nodes:\n"
        "  - name: ha_catalog\n"
        "    params:\n"
        "      current_room: \"Гостиная\"\n"
        "      refresh_interval_ms: 1000\n"
        "      keep: 1\n"
        "local_debug_enabled: true\ndebug_dump_prompt: true\n",
        encoding="utf-8",
    )
    apply_overlay(models, OVERLAY)
    cfg = yaml.safe_load((fc / "config.yaml").read_text(encoding="utf-8"))
    catalog = next(n for n in cfg["nodes"] if n["name"] == "ha_catalog")["params"]
    assert catalog["current_room"] == "Гостиная"
    assert catalog["refresh_interval_ms"] == 60000
    assert catalog["keep"] == 1
    assert cfg["local_debug_enabled"] is False and cfg["debug_dump_prompt"] is False
    tts = yaml.safe_load((models / "tts/model/config.yaml").read_text(encoding="utf-8"))
    assert tts["local_debug_enabled"] is False


def test_overlay_disables_nested_debug_flags(tmp_path):
    models = tmp_path / "model"
    fc = models / "function_calling/model"
    fc.mkdir(parents=True)
    (fc / "config.yaml").write_text(
        "nodes:\n"
        "  - name: mcp_completion_pickup\n"
        "    params:\n"
        "      local_debug_enabled: true\n"
        "      debug_dump_prompt: true\n"
        "  - name: other\n"
        "    params:\n"
        "      local_debug_enabled: true\n"
        "      keep: 7\n",
        encoding="utf-8",
    )
    apply_overlay(models, OVERLAY)
    cfg = yaml.safe_load((fc / "config.yaml").read_text(encoding="utf-8"))
    assert all(n["params"]["local_debug_enabled"] is False for n in cfg["nodes"])
    assert cfg["nodes"][0]["params"]["debug_dump_prompt"] is False
    assert cfg["nodes"][1]["params"]["keep"] == 7


def test_overlay_preserves_multiline_prompt_strings(tmp_path):
    models = tmp_path / "model"
    fc = models / "function_calling/model"
    fc.mkdir(parents=True)
    (fc / "config.yaml").write_text(
        'nodes: []\ntemplate:\n  prefix: "system<|role_sep|>\\n"\n  suffix: "<|message_sep|>\\n\\n"\n',
        encoding="utf-8",
    )
    apply_overlay(models, OVERLAY)
    raw = (fc / "config.yaml").read_text(encoding="utf-8")
    assert '"system<|role_sep|>\\n"' in raw
    cfg = yaml.safe_load(raw)
    assert cfg["template"]["prefix"] == "system<|role_sep|>\n"
    assert cfg["template"]["suffix"] == "<|message_sep|>\n\n"


def test_overlay_writes_standalone_runtime_configs(tmp_path):
    models = tmp_path / "model"
    fc = models / "function_calling/model"
    tts = models / "tts/model"
    fc.mkdir(parents=True)
    tts.mkdir(parents=True)
    (fc / "config.yaml").write_text(
        'nodes:\n  - name: ha_catalog\n    params:\n      current_room: "Гостиная"\n'
        'local_debug_enabled: true\n',
        encoding="utf-8",
    )
    (tts / "config.yaml").write_text(
        'nodes: []\nlocal_debug_enabled: true\ndebug_dump_prompt: true\n', encoding="utf-8"
    )
    changed = apply_overlay(models, OVERLAY)
    assert "function_calling/model/runtime.yaml" in changed
    assert "tts/model/runtime.yaml" in changed
    fc_cfg = yaml.safe_load((fc / "config.yaml").read_text(encoding="utf-8"))
    fc_rt = yaml.safe_load((fc / "runtime.yaml").read_text(encoding="utf-8"))
    tts_cfg = yaml.safe_load((tts / "config.yaml").read_text(encoding="utf-8"))
    tts_rt = yaml.safe_load((tts / "runtime.yaml").read_text(encoding="utf-8"))
    # config.yaml остаётся без runtime-полей, runtime.yaml — самостоятельный runtime root
    assert "runtime_root" not in fc_cfg and "num_threads" not in fc_cfg
    assert "runtime_root" not in tts_cfg and "num_threads" not in tts_cfg
    assert fc_rt["num_threads"] == 2
    assert fc_rt["model_environments"]["mcp"]["type"] == "mcp"
    assert fc_rt["model_environments"]["mcp"]["mcp"]["protocol_version"] == "2025-11-25"
    assert fc_rt["model_environments"]["llm_pool"]["type"] == "thread_pool"
    assert fc_rt["local_debug_enabled"] is False and fc_rt["debug_dump_prompt"] is False
    assert tts_rt["num_threads"] == 1
    assert tts_rt["local_debug_enabled"] is False and tts_rt["debug_dump_prompt"] is False
