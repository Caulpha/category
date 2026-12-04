"""DSN selection without requiring GTK or a live database."""

from __future__ import annotations

import json
from pathlib import Path

from category_app import db


def test_env_dsn_wins(monkeypatch, tmp_path: Path) -> None:
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"database": {"dsn": "postgresql://u:conf@h/db"}}), encoding="utf-8")
    monkeypatch.setenv("CATEGORY_CONFIG", str(config))
    monkeypatch.setenv("CATEGORY_DSN", "postgresql://u:env@h/db")
    assert db.dsn() == "postgresql://u:env@h/db"


def test_config_dsn_is_used_without_env(monkeypatch, tmp_path: Path) -> None:
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"database": {"dsn": "postgresql://u:conf@h/db"}}), encoding="utf-8")
    monkeypatch.setenv("CATEGORY_CONFIG", str(config))
    monkeypatch.delenv("CATEGORY_DSN", raising=False)
    assert db.dsn() == "postgresql://u:conf@h/db"


def test_bad_config_falls_back(monkeypatch, tmp_path: Path) -> None:
    config = tmp_path / "config.json"
    config.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("CATEGORY_CONFIG", str(config))
    monkeypatch.delenv("CATEGORY_DSN", raising=False)
    assert db.dsn() == db.DEFAULT_DSN
