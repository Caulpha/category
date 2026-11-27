from __future__ import annotations

import json
from pathlib import Path

import pytest

from category_app.config import Config, ConfigError


def test_defaults_and_clamping_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config = Config(path)
    assert config.data["multae"]["history_versions"] == 3
    assert config.data["history"]["max_versions"] == 10
    assert config.data["shortcuts"]["command_palette"] == "<Control>k"

    config.data["multae"]["history_versions"] = 999
    config.data["history"]["max_days"] = 0
    config.save()

    loaded = Config(path)
    assert loaded.data["multae"]["history_versions"] == 20
    assert loaded.data["history"]["max_days"] == 2
    assert oct(path.stat().st_mode & 0o777) == "0o600"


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
