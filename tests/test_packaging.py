"""Packaging metadata and the doctor command's public surface."""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path

from category_app import __version__, paths
from category_app.doctor import Check, redact_dsn, render

ROOT = Path(__file__).resolve().parents[1]


def _project() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def test_version_matches_pyproject() -> None:
    assert _project()["project"]["version"] == __version__


def test_console_script_and_data_files() -> None:
    project = _project()
    scripts = project["project"]["scripts"]
    assert scripts["category"] == "category_app.desktop_shell:main"
    assert scripts["category-web"] == "category_app.desktop_shell:main"
    assert scripts["category-gtk"] == "category_app.cli:main"
    assert "category-tk" not in scripts
    assert "markdown-it-py>=3" in project["project"]["dependencies"]
    assert "Pillow>=10" in project["project"]["dependencies"]
    packages = project["tool"]["setuptools"]["packages"]["find"]["include"]
    assert "multae*" in packages
    assert "category_tk*" not in packages
    data_files = project["tool"]["setuptools"]["data-files"]
    assert data_files["share/applications"] == [
        "packaging/category.desktop",
        "packaging/category-gtk.desktop",
    ]
    assert "migrations/*.sql" in data_files["share/category/migrations"]


def test_desktop_entry_is_relocatable() -> None:
    text = (ROOT / "packaging/category.desktop").read_text(encoding="utf-8")
    assert "Exec=category" in text
    assert "TryExec=category" in text
    assert "StartupWMClass=category-web" in text
    assert "/home/" not in text
    assert "Path=" not in text


def test_gtk_desktop_entry_is_relocatable() -> None:
    text = (ROOT / "packaging/category-gtk.desktop").read_text(encoding="utf-8")
    assert "Exec=category-gtk" in text
    assert "TryExec=category-gtk" in text
    assert "StartupWMClass=category" in text
    assert "/home/" not in text
    assert "Path=" not in text


def test_doctor_redacts_database_password() -> None:
    assert redact_dsn("postgresql://u:secret@localhost:5432/category") == (
        "postgresql://u:***@localhost:5432/category"
    )
    assert redact_dsn("postgresql://u@localhost/category") == (
        "postgresql://u@localhost/category"
    )


def test_doctor_render_marks_failure() -> None:
    text = render([
        Check("python", "ok", "3.12.3"),
        Check("GTK 4", "fail", "missing"),
    ])
    assert "category " + __version__ in text
    assert "[ok] python: 3.12.3" in text
    assert "[fail] GTK 4: missing" in text
    assert text.endswith("doctor: fail")


def test_source_checkout_keeps_local_data_and_migrations() -> None:
    assert paths.is_source_tree()
    assert paths.data_home() == ROOT
    assert paths.migrations_dir() == ROOT / "migrations"


def test_installed_layout_uses_xdg_data(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(paths, "is_source_tree", lambda: False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert paths.data_home() == tmp_path / "category"


def test_migrations_env_override(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CATEGORY_MIGRATIONS_DIR", str(tmp_path))
    assert paths.migrations_dir() == tmp_path


def test_frozen_bundle_finds_migrations(monkeypatch, tmp_path: Path) -> None:
    bundle = tmp_path / "bundle"
    migrations = bundle / "migrations"
    migrations.mkdir(parents=True)
    monkeypatch.setattr(paths, "SOURCE_ROOT", tmp_path / "checkout")
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    assert paths.migrations_dir() == migrations
