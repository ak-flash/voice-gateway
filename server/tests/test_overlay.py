import yaml

from scripts.apply_overlay import apply_overlay, deep_merge


def test_deep_merge_keeps_base_keys():
    base = {"a": 1, "nested": {"x": 1, "y": 2}}
    patch = {"nested": {"y": 3, "z": 4}, "b": 2}
    out = deep_merge(base, patch)
    assert out == {"a": 1, "b": 2, "nested": {"x": 1, "y": 3, "z": 4}}
    assert base["nested"]["y"] == 2


def test_apply_overlay(tmp_path):
    models = tmp_path / "model"
    (models / "core").mkdir(parents=True)
    (models / "core/config.yaml").write_text("keep: 1\nlocal_debug_enabled: true\ndebug_dump_prompt: true\n", encoding="utf-8")
    (models / "offline_assistant/model").mkdir(parents=True)
    (models / "offline_assistant/model/config.yaml").write_text(
        "function_calling: config_function_calling.yaml\ntts: config_tts.yaml\nkeep_me: 42\n", encoding="utf-8"
    )
    changed = apply_overlay(models, __import__("pathlib").Path("config/overlay"))
    assert "core/config.yaml" in changed
    core = yaml.safe_load((models / "core/config.yaml").read_text(encoding="utf-8"))
    assert core["keep"] == 1
    assert core["local_debug_enabled"] is False
    assert core["debug_dump_prompt"] is False
    graph_a = yaml.safe_load((models / "offline_assistant/model/config.yaml").read_text(encoding="utf-8"))
    assert graph_a["keep_me"] == 42
    assert graph_a["function_calling"] == "config_function_calling_stub.yaml"
    assert graph_a["tts"] == "config_tts_stub.yaml"
    fc = yaml.safe_load((models / "function_calling/model/config.yaml").read_text(encoding="utf-8"))
    assert fc["ha_catalog"]["refresh_period_s"] == 60
    assert fc["local_debug_enabled"] is False


def test_overlay_update_keeps_current_room_and_flags(tmp_path):
    models = tmp_path / "model"
    fc = models / "function_calling/model"
    fc.mkdir(parents=True)
    (fc / "config.yaml").write_text(
        "ha_catalog:\n  current_room: \"Гостиная\"\n  keep: 1\nlocal_debug_enabled: true\ndebug_dump_prompt: true\n",
        encoding="utf-8",
    )
    apply_overlay(models, __import__("pathlib").Path("config/overlay"))
    cfg = yaml.safe_load((fc / "config.yaml").read_text(encoding="utf-8"))
    assert cfg["ha_catalog"]["current_room"] == "Гостиная"
    assert cfg["ha_catalog"]["keep"] == 1
    assert cfg["ha_catalog"]["refresh_period_s"] == 60
    assert cfg["local_debug_enabled"] is False and cfg["debug_dump_prompt"] is False
    tts = yaml.safe_load((models / "tts/model/config.yaml").read_text(encoding="utf-8"))
    assert tts["voice"] == "voice_1" and tts["local_debug_enabled"] is False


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
    apply_overlay(models, __import__("pathlib").Path("config/overlay"))
    cfg = yaml.safe_load((fc / "config.yaml").read_text(encoding="utf-8"))
    assert all(n["params"]["local_debug_enabled"] is False for n in cfg["nodes"])
    assert cfg["nodes"][0]["params"]["debug_dump_prompt"] is False
    assert cfg["nodes"][1]["params"]["keep"] == 7
