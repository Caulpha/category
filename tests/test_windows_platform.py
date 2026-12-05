"""Platform-specific locations and the external opener boundary."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from category_app import config, diagnostics, history, paths, semantic
from category_app import openers


def _windows(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(paths, "WINDOWS", True)
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))


def test_windows_directories(monkeypatch, tmp_path: Path) -> None:
    _windows(monkeypatch, tmp_path)
    monkeypatch.setattr(paths, "is_source_tree", lambda: False)
    assert paths.config_dir() == tmp_path / "roaming" / "category"
    assert paths.platform_data_home() == tmp_path / "local" / "category"
    assert paths.cache_home() == tmp_path / "local" / "category"
    assert paths.state_home() == tmp_path / "local" / "category"
    assert paths.data_home() == tmp_path / "local" / "category"


def test_windows_data_override(monkeypatch, tmp_path: Path) -> None:
    _windows(monkeypatch, tmp_path)
    monkeypatch.setenv("CATEGORY_DATA_DIR", str(tmp_path / "portable"))
    assert paths.data_home() == tmp_path / "portable"


def test_windows_config_and_data_consumers(monkeypatch, tmp_path: Path) -> None:
    _windows(monkeypatch, tmp_path)
    monkeypatch.delenv("CATEGORY_CONFIG", raising=False)
    monkeypatch.delenv("CATEGORY_HISTORY_DIR", raising=False)
    monkeypatch.delenv("CATEGORY_LOG_PATH", raising=False)
    assert config.config_path() == tmp_path / "roaming" / "category" / "config.json"
    assert history.history_root() == tmp_path / "local" / "category" / "history"
    assert semantic._category_data_root() == tmp_path / "local" / "category"
    assert diagnostics.log_path() == tmp_path / "local" / "category" / "category.log"


def test_windows_system_open_uses_startfile(monkeypatch, tmp_path: Path) -> None:
    called: list[str] = []
    fake_os = SimpleNamespace(
        name="nt",
        startfile=lambda value: called.append(value),
    )
    monkeypatch.setattr(openers, "os", fake_os)
    path = tmp_path / "note.md"
    path.write_text("x", encoding="utf-8")
    result = openers.system_open(path)
    assert result.ok
    assert result.command == "os.startfile"
    assert called == [str(path)]


def test_pg_dump_override(monkeypatch, tmp_path: Path) -> None:
    binary = tmp_path / "pg_dump"
    binary.write_text("", encoding="utf-8")
    monkeypatch.setenv("CATEGORY_PG_DUMP", str(binary))
    assert paths.find_pg_dump() == str(binary)


def test_windows_doctor_does_not_require_webkit(monkeypatch) -> None:
    from category_app import doctor

    monkeypatch.setattr(paths, "WINDOWS", True)
    monkeypatch.setattr(doctor, "_database", lambda: [])
    monkeypatch.setattr(doctor, "_paths", lambda: [])
    monkeypatch.setattr(doctor, "paths", paths)
    checks = doctor.collect_checks()
    names = {check.name for check in checks}
    assert "Tkinter" in names
    assert "GTK 4" not in names
    assert "WebKit 6" not in names


def test_find_pg_restore_prefers_explicit_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = tmp_path / "pg_restore"
    tool.write_text("")
    monkeypatch.setenv("CATEGORY_PG_RESTORE", str(tool))
    assert paths.find_pg_restore() == str(tool)


def test_find_pg_restore_uses_dump_sibling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dump = tmp_path / "pg_dump"
    dump.write_text("")
    sibling = tmp_path / "pg_restore"
    sibling.write_text("")
    monkeypatch.delenv("CATEGORY_PG_RESTORE", raising=False)
    monkeypatch.setenv("CATEGORY_PG_DUMP", str(dump))
    assert paths.find_pg_restore() == str(sibling)


def test_find_pg_restore_falls_back_to_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = tmp_path / "pg_restore"
    tool.write_text("")
    monkeypatch.delenv("CATEGORY_PG_RESTORE", raising=False)
    monkeypatch.delenv("CATEGORY_PG_DUMP", raising=False)
    monkeypatch.setattr(paths.shutil, "which", lambda name: str(tool) if name == "pg_restore" else None)
    assert paths.find_pg_restore() == str(tool)


def test_find_postgres_bin_uses_frozen_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = tmp_path / "bundle"
    binary_dir = bundle / "pgsql" / "bin"
    binary_dir.mkdir(parents=True)
    for name in ("pg_ctl", "postgres"):
        (binary_dir / name).write_text("")
    monkeypatch.delenv("CATEGORY_PG_BIN", raising=False)
    monkeypatch.setattr(paths.sys, "_MEIPASS", str(bundle), raising=False)
    assert paths.find_postgres_bin() == str(binary_dir.resolve())


def test_find_pg_dump_prefers_the_bundled_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary_dir = tmp_path / "bundle" / "pgsql" / "bin"
    binary_dir.mkdir(parents=True)
    for name in ("pg_ctl", "postgres", "pg_dump"):
        (binary_dir / name).write_text("")
    monkeypatch.delenv("CATEGORY_PG_DUMP", raising=False)
    monkeypatch.setenv("CATEGORY_PG_BIN", str(binary_dir))
    monkeypatch.setattr(
        paths.shutil, "which", lambda name: str(tmp_path / "system" / name)
    )
    assert paths.find_pg_dump() == str(binary_dir / "pg_dump")


def test_postgres_data_dir_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CATEGORY_PG_DATA", str(tmp_path / "pgdata"))
    assert paths.postgres_data_dir() == tmp_path / "pgdata"
    assert paths.postgres_connection_path() == tmp_path / "pgdata-connection.json"
    assert paths.postgres_log_path() == tmp_path / "pgdata.log"


def test_postgres_path_overrides_tolerate_trailing_spaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary_dir = tmp_path / "pgsql" / "bin"
    binary_dir.mkdir(parents=True)
    for name in ("pg_ctl", "postgres"):
        (binary_dir / name).write_text("")
    monkeypatch.setenv("CATEGORY_PG_BIN", f" {binary_dir} ")
    monkeypatch.setenv("CATEGORY_PG_DATA", f" {tmp_path / 'data'} ")
    assert paths.find_postgres_bin() == str(binary_dir.resolve())
    assert paths.postgres_data_dir() == tmp_path / "data"
