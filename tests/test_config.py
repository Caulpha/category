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
    config.font_size = 999
    assert config.new_file_format == "multae"
    assert config.font_size == FONT_SIZE_MAX
    config.save()

    loaded = Config(path)
    assert loaded.new_file_format == "multae"
    assert loaded.font_size == FONT_SIZE_MAX


def test_invalid_new_file_format_falls_back_to_md(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config = Config(path)
    config.data["editor"]["new_file_format"] = "not a format"
    config.save()
    loaded = Config(path)
    assert loaded.new_file_format == "md"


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


def test_graph_hidden_tags_round_trip_and_restore(tmp_path):
    from category_app.config import Config

    path = tmp_path / "config.json"
    cfg = Config(path)
    assert cfg.data["graph_hidden_tags"] == []
    assert cfg.hide_graph_root(12) is True
    assert cfg.hide_graph_root(12) is False
    cfg.data["graph_hidden_tags"].append("bad")
    cfg.save()
    loaded = Config(path)
    assert loaded.data["graph_hidden_tags"] == [12]
    assert loaded.restore_graph_roots() == 1
    loaded.save()
    assert Config(path).data["graph_hidden_tags"] == []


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


def test_database_mode_round_trips_and_defaults_to_external(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config = Config(path)
    assert config.database_mode() == "external"
    config.set_database("embedded", "postgresql://postgres:secret@127.0.0.1:55432/category")
    config.save()
    loaded = Config(path)
    assert loaded.database_mode() == "embedded"
    assert loaded.database_dsn().startswith("postgresql://postgres:")
    loaded.set_database("external", "")
    loaded.save()
    assert Config(path).database_mode() == "external"


def test_database_mode_rejects_unknown_values(tmp_path: Path) -> None:
    config = Config(tmp_path / "config.json")
    with pytest.raises(ValueError, match="unknown database mode"):
        config.set_database("sqlite", "")
    config.data["database"]["mode"] = "sqlite"
    assert config.database_mode() == "external"
