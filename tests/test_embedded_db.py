"""Tests for the app-managed PostgreSQL cluster."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from category_app import embedded_db, paths


def _system_postgres_bin() -> Path | None:
    for candidate in sorted(Path("/usr/lib/postgresql").glob("*/bin")):
        if (candidate / "initdb").is_file() and (candidate / "pg_ctl").is_file():
            return candidate
    return None


def test_embedded_info_dsn_quotes_credentials() -> None:
    info = embedded_db.EmbeddedInfo(
        bin_dir=Path("/bin"),
        data_dir=Path("/data"),
        port=55432,
        user="user name",
        database="category",
        password="p@ss/word?",
    )
    assert info.dsn() == (
        "postgresql://user%20name:p%40ss%2Fword%3F@127.0.0.1:55432/category"
    )
    assert info.dsn("other").endswith("/other")


def test_discover_returns_none_without_binaries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "find_postgres_bin", lambda: None)
    assert embedded_db.EmbeddedPostgres.discover() is None
    assert embedded_db.EmbeddedPostgres.is_available() is False


def test_start_embedded_without_binaries_reports_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(paths, "find_postgres_bin", lambda: None)
    with pytest.raises(embedded_db.EmbeddedDatabaseError, match="没有内置 PostgreSQL"):
        embedded_db.start_embedded()


@pytest.mark.skipif(_system_postgres_bin() is None, reason="PostgreSQL server not installed")
def test_embedded_cluster_starts_creates_database_and_stops(tmp_path: Path) -> None:
    import psycopg

    bin_dir = _system_postgres_bin()
    assert bin_dir is not None
    data = tmp_path / "data"
    manager = embedded_db.EmbeddedPostgres(bin_dir, data)
    dsn = manager.start()
    try:
        assert manager.initialized
        assert manager.status()[0] is True
        assert manager.dsn == dsn
        with psycopg.connect(dsn) as conn:
            assert conn.execute("select current_database()").fetchone() == ("category",)
            assert conn.execute("select current_user").fetchone() == ("postgres",)
        # Starting an already-running cluster is idempotent.
        assert manager.start() == dsn
        assert (data / "PG_VERSION").is_file()
        assert manager.meta_path.stat().st_mode & 0o777 == 0o600
    finally:
        manager.stop()
    assert manager.status() == (False, None)


@pytest.mark.skipif(_system_postgres_bin() is None, reason="PostgreSQL server not installed")
def test_start_rejects_a_non_cluster_data_directory(tmp_path: Path) -> None:
    bin_dir = _system_postgres_bin()
    assert bin_dir is not None
    data = tmp_path / "data"
    data.mkdir()
    (data / "junk.txt").write_text("not a cluster")
    manager = embedded_db.EmbeddedPostgres(bin_dir, data)
    with pytest.raises(embedded_db.EmbeddedDatabaseError, match="非空"):
        manager.start()


def test_start_server_does_not_capture_pg_ctl_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    manager = embedded_db.EmbeddedPostgres(tmp_path / "bin", tmp_path / "data")
    captured: dict[str, object] = {}

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        captured.update(kwargs)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(embedded_db, "_run", fake_run)
    manager._start_server(55432)
    assert captured["capture"] is False
