from __future__ import annotations

import json
from pathlib import Path

import pytest

from category_app.config import Config, ConfigError, FONT_SIZE_MAX


def test_defaults_and_clamping_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config = Config(path)
    assert config.data["multae"]["history_versions"] == 3
    assert config.data["history"]["max_versions"] == 10
    assert config.data["shortcuts"]["command_palette"] == "<Control>k"
    assert config.data["shortcuts"]["toggle_preview"] == "<Control>q"
    assert config.data["shortcuts"]["insert_time"] == "<Control>t"
    assert config.new_file_format == "md"
    assert config.font_size == 13

    config.data["multae"]["history_versions"] = 999
    config.data["history"]["max_days"] = 0
    config.save()

    loaded = Config(path)
    assert loaded.data["multae"]["history_versions"] == 20
    assert loaded.data["history"]["max_days"] == 2
    assert oct(path.stat().st_mode & 0o777) == "0o600"


def test_new_file_format_and_font_size_are_normalized(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config = Config(path)
    config.new_file_format = ".MULTAE"
    config.font_size = 30
    assert config.new_file_format == "multae"
    assert config.font_size == 30
    config.font_size = 999
    assert config.font_size == FONT_SIZE_MAX
    config.save()

    loaded = Config(path)
    assert loaded.new_file_format == "multae"
    assert loaded.font_size == FONT_SIZE_MAX


def test_semantic_model_and_endpoint_are_normalized(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config = Config(path)
    assert config.data["semantic"]["model"] == "bge-small-zh-v1.5"
    assert config.data["semantic"]["api_base"] == ""
    assert config.data["semantic"]["api_key"] == ""

    config.data["semantic"].update(
        {
            "backend": "REMOTE",
            "model": "  Qwen/Qwen3-Embedding-0.6B  ",
            "api_base": " http://localhost:8000/v1/ ",
            "api_key": " secret ",
        }
    )
    config.save()
    loaded = Config(path)
    assert loaded.data["semantic"]["backend"] == "local"
    assert loaded.data["semantic"]["model"] == "Qwen/Qwen3-Embedding-0.6B"
    assert loaded.data["semantic"]["api_base"] == "http://localhost:8000/v1/"
    assert loaded.data["semantic"]["api_key"] == "secret"

    loaded.data["semantic"].update({"backend": "remote", "model": "  "})
    loaded.save()
    loaded = Config(path)
    assert loaded.data["semantic"]["backend"] == "remote"
    assert loaded.data["semantic"]["model"] == "bge-small-zh-v1.5"


def test_theme_defaults_and_normalizes(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config = Config(path)
    assert config.theme == "system"

    config.theme = "DARK"
    assert config.theme == "dark"
    config.theme = "sepia"
    assert config.theme == "system"
    config.theme = "light"
    config.save()

    loaded = Config(path)
    assert loaded.theme == "light"

    loaded.data["ui"]["theme"] = "not-a-theme"
    loaded.save()
    assert Config(path).theme == "system"


def test_invalid_new_file_format_falls_back_to_md(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config = Config(path)
    config.data["editor"]["new_file_format"] = "not a format"
    config.save()
    loaded = Config(path)
    assert loaded.new_file_format == "md"


def test_mask_settings_defaults_and_normalization(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config = Config(path)
    assert config.mask_default_enabled is False
    assert config.mask_color == "#3f3f46"
    assert config.mask_mode == "center"
    assert config.mask_window == 6

    config.mask_default_enabled = True
    config.mask_color = "#ABCDEF"
    config.mask_mode = "down"
    config.mask_window = 999
    config.save()

    loaded = Config(path)
    assert loaded.mask_default_enabled is True
    assert loaded.mask_color == "#abcdef"
    assert loaded.mask_mode == "down"
    assert loaded.mask_window == 50

    loaded.data["editor"]["mask_color"] = "red"
    loaded.data["editor"]["mask_mode"] = "sideways"
    loaded.data["editor"]["mask_window"] = "bad"
    loaded.save()
    normalized = Config(path)
    assert normalized.mask_color == "#3f3f46"
    assert normalized.mask_mode == "center"
    assert normalized.mask_window == 6


def test_vim_clipboard_defaults_off_and_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config = Config(path)
    assert config.vim_clipboard is False
    config.vim_clipboard = True
    config.save()
    assert Config(path).vim_clipboard is True

    loaded = Config(path)
    loaded.data["editor"]["vim_clipboard"] = "yes"
    loaded.save()
    assert Config(path).vim_clipboard is True


def test_old_shortcut_config_gets_preview_default(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"shortcuts": {"command_palette": "<Control>k"}}),
        encoding="utf-8",
    )
    config = Config(path)
    assert config.data["shortcuts"]["toggle_preview"] == "<Control>q"


def test_invalid_json_reports_path(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text("{broken", encoding="utf-8")
    with pytest.raises(ConfigError, match="不是合法 JSON"):
        Config(path)


def test_save_strips_runtime_private_fields(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config = Config(path)
    config.data["search_trees"] = [{"name": "x", "_results": [1], "parent_node": {}}]
    config.save()
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["search_trees"] == [{"name": "x"}]


def test_notes_plugin_settings_round_trip(tmp_path):
    from category_app.config import Config

    cfg = Config(tmp_path / "config.json")
    assert cfg.plugin_settings("notes") == {
        "enabled": True,
        "copy_tags": True,
        "copy_edges": True,
        "tag_id": None,
    }
    cfg.update_plugin_settings("notes", {"enabled": False, "tag_id": 7})
    assert cfg.plugin_settings("notes")["enabled"] is False
    assert cfg.plugin_settings("notes")["tag_id"] == 7
    assert Config(tmp_path / "config.json").plugin_settings("notes")["tag_id"] == 7


def test_graph_roots_default_empty_and_round_trip(tmp_path):
    from category_app.config import Config

    path = tmp_path / "config.json"
    cfg = Config(path)
    assert cfg.data["graph_roots"] == []
    assert cfg.data["virtual_roots"] == []
    assert cfg.add_graph_root(12) is True
    assert cfg.add_graph_root(12) is False
    cfg.data["graph_roots"].append("bad")
    cfg.save()
    loaded = Config(path)
    assert loaded.data["graph_roots"] == [12]
    assert loaded.remove_graph_root(12) is True
    assert loaded.remove_graph_root(12) is False
    loaded.save()
    assert Config(path).data["graph_roots"] == []


def test_old_graph_hidden_list_does_not_populate_graph_roots(tmp_path):
    from category_app.config import Config

    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"graph_hidden_tags": [1, 2, 3]}), encoding="utf-8"
    )
    config = Config(path)
    assert config.data["graph_roots"] == []
    assert "graph_hidden_tags" not in config.data


def test_graph_highlight_colors_round_trip_and_validation(tmp_path):
    from category_app.config import Config

    path = tmp_path / "config.json"
    cfg = Config(path)
    assert cfg.graph_highlight_colors == ["#8b5cf6"]
    cfg.graph_highlight_colors = ["#8b5cf6", " #ff00aa ", "#8b5cf6", ""]
    cfg.save()
    loaded = Config(path)
    assert loaded.graph_highlight_colors == ["#8b5cf6", "#ff00aa"]
    loaded.data["graph"]["highlight_colors"] = ["bad", 3, "red"]
    loaded._validate()
    assert loaded.graph_highlight_colors == ["bad", "red"]


def test_recent_files_are_deduplicated_limited_and_persisted(tmp_path):
    from category_app.config import RECENT_FILES_LIMIT

    path = tmp_path / "config.json"
    config = Config(path)
    files = []
    for index in range(RECENT_FILES_LIMIT + 2):
        item = tmp_path / f"note-{index}.md"
        item.write_text(str(index), encoding="utf-8")
        files.append(item)
        assert config.remember_recent_file(item, item.name, index + 1)
    assert len(config.recent_files()) == RECENT_FILES_LIMIT
    assert config.recent_files()[0]["path"] == str(files[-1].resolve())
    assert config.recent_files()[-1]["path"] == str(files[2].resolve())

    assert config.remember_recent_file(files[4], "renamed.md", 5)
    assert config.recent_files()[0] == {
        "path": str(files[4].resolve()),
        "name": "renamed.md",
        "file_id": 5,
    }
    config.save()

    loaded = Config(path)
    assert loaded.recent_files()[0]["name"] == "renamed.md"
    assert len(loaded.recent_files()) == RECENT_FILES_LIMIT


def test_recent_files_ignore_missing_and_invalid_paths(tmp_path):
    path = tmp_path / "config.json"
    config = Config(path)
    missing = tmp_path / "missing.md"
    assert not config.remember_recent_file(missing, missing.name)
    config.data["recent_files"] = [
        {"path": str(missing), "name": "gone"},
        {"path": "", "name": "blank"},
        {"path": 3},
        {"path": str(tmp_path / "good.md"), "name": "good", "file_id": "7"},
    ]
    good = tmp_path / "good.md"
    good.write_text("ok", encoding="utf-8")
    config.save()
    recent = config.recent_files()
    assert recent[1] == {"path": str(good.resolve()), "name": "good", "file_id": 7}


def test_recent_files_can_be_removed_and_cleared(tmp_path):
    path = tmp_path / "config.json"
    config = Config(path)
    first = tmp_path / "first.md"
    second = tmp_path / "second.md"
    first.write_text("first", encoding="utf-8")
    second.write_text("second", encoding="utf-8")
    config.remember_recent_file(first, first.name, 1)
    config.remember_recent_file(second, second.name, 2)
    config.data["recent_files"].append({"path": str(tmp_path / "missing.md"), "name": "gone"})

    assert not config.remove_recent_file(tmp_path / "not-there.md")
    assert config.remove_recent_file(first)
    assert [item["path"] for item in config.recent_files()] == [
        str(second.resolve()),
        str((tmp_path / "missing.md").resolve()),
    ]
    config.save()
    assert len(Config(path).recent_files()) == 2

    assert config.clear_recent_files() == 2
    assert config.recent_files() == []
    config.save()
    assert Config(path).recent_files() == []


def test_quick_input_settings_defaults_and_normalization(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config = Config(path)
    assert config.quick_input_enabled is True
    assert config.quick_input_key == "Tab"
    assert config.quick_input_items == []
    assert config.auto_pair_enabled is True

    config.quick_input_enabled = False
    config.quick_input_key = "ctrl+j"
    config.quick_input_items = [
        {"from": "sig", "to": "signature"},
        {"from": "SIG", "to": "shadowed"},
        {"from": "", "to": "ignored"},
    ]
    config.auto_pair_enabled = False
    config.save()

    loaded = Config(path)
    assert loaded.quick_input_enabled is False
    assert loaded.quick_input_key == "ctrl+j"
    assert loaded.quick_input_items == [{"from": "sig", "to": "signature"}]
    assert loaded.auto_pair_enabled is False

    loaded.data["editor"]["quick_input_key"] = 123
    loaded.data["editor"]["quick_input_items"] = "not-a-list"
    loaded.data["editor"]["quick_input_enabled"] = 0
    loaded.data["editor"]["auto_pair_enabled"] = 0
    loaded.save()

    normalised = Config(path)
    assert normalised.quick_input_key == "Tab"
    assert normalised.quick_input_items == []
    assert normalised.quick_input_enabled is False
    assert normalised.auto_pair_enabled is False
