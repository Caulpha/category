"""Packaging metadata and the doctor command's public surface."""

from __future__ import annotations

import importlib.util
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
    assert project["project"]["scripts"]["category"] == "category_app.cli:main"
    assert project["project"]["scripts"]["category-tk"] == "category_tk.app:main"
    assert "markdown-it-py>=3" in project["project"]["dependencies"]
    assert "Pillow>=10" in project["project"]["dependencies"]
    packages = project["tool"]["setuptools"]["packages"]["find"]["include"]
    assert "multae*" in packages
    assert "category_tk*" in packages
    data_files = project["tool"]["setuptools"]["data-files"]
    assert data_files["share/applications"] == ["packaging/category.desktop"]
    assert "migrations/*.sql" in data_files["share/category/migrations"]


def test_desktop_entry_is_relocatable() -> None:
    text = (ROOT / "packaging/category.desktop").read_text(encoding="utf-8")
    assert "Exec=category" in text
    assert "TryExec=category" in text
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


def test_windows_spec_bundles_doctor_dependencies() -> None:
    """A frozen Tk build must still satisfy the shared doctor checks."""
    spec = (ROOT / "packaging/windows/category_tk.spec").read_text(encoding="utf-8")
    hidden = next(
        line for line in spec.splitlines() if line.lstrip().startswith("hiddenimports=")
    )
    for name in ("psycopg_binary", "psycopg.rows", "markdown_it", "PIL"):
        assert f'"{name}"' in hidden


def test_windows_spec_bundles_postgresql_when_present() -> None:
    spec = (ROOT / "packaging/windows/category_tk.spec").read_text(encoding="utf-8")
    assert 'PG_ROOT = ROOT / "pgsql"' in spec
    assert 'DATAS.append((str(PG_ROOT), "pgsql"))' in spec
    build = (ROOT / "packaging/windows/build.ps1").read_text(encoding="utf-8")
    assert "fetch_postgres.py" in build
    assert "category-tk-windows.zip" in build
    # Compress-Archive can produce a zero-byte archive for this large tree.
    assert "tar.exe -a -c -f" in build
    assert "Compress-Archive -Path" not in build


def _fetch_module():
    path = ROOT / "packaging/windows/fetch_postgres.py"
    spec = importlib.util.spec_from_file_location("fetch_postgres", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_fetch_postgres_bundles_vc_runtime(tmp_path: Path) -> None:
    module = _fetch_module()
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    for name in module.VC_DLLS:
        (runtime / name).write_bytes(b"dll")
    output = tmp_path / "pgsql"
    module._copy_vc_runtime(output, runtime)
    for name in module.VC_DLLS:
        assert (output / "bin" / name).read_bytes() == b"dll"


def test_fetch_postgres_pins_the_binary_archive() -> None:
    module = (ROOT / "packaging/windows/fetch_postgres.py").read_text(encoding="utf-8")
    assert 'VERSION = "17.5-1"' in module
    assert "795196df1b2855fd0c7fb52629c6cc16acaa85819912e732bd4c46863e77eb30" in module
    assert '"pgsql/bin/"' in module
    assert '"pgsql/lib/"' in module
    assert '"pgsql/share/"' in module


def test_inno_setup_is_per_user_and_stops_the_embedded_database() -> None:
    script = (ROOT / "packaging/windows/category.iss").read_text(encoding="utf-8")
    assert "PrivilegesRequired=lowest" in script
    assert "DefaultDirName={localappdata}\\Programs\\{#MyAppName}" in script
    assert "--stop-embedded" in script
    assert "taskkill.exe" in script
    assert "CurUninstallStepChanged" in script
    assert "desktopicon" in script
    assert 'MessagesFile: "ChineseSimplified.isl"' in script
    assert (ROOT / "packaging/windows/ChineseSimplified.isl").is_file()


def test_build_script_compiles_the_installer_when_iscc_is_available() -> None:
    build = (ROOT / "packaging/windows/build.ps1").read_text(encoding="utf-8")
    assert "ISCC.exe" in build
    assert "packaging\\windows\\category.iss" in build
    assert "Category-Setup-0.1.0.exe" in build
