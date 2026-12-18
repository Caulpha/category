from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest

from category_app import backup


def _fake_dump(dsn: str, path):
    path.write_bytes(b"custom dump")


def _make_roots(tmp_path):
    managed = tmp_path / "managed"
    history = tmp_path / "history"
    vectors = tmp_path / "vectors"
    plugins = tmp_path / "plugins"
    managed.mkdir()
    history.mkdir()
    vectors.mkdir()
    plugins.mkdir()
    (managed / "paper.md").write_text("hello", encoding="utf-8")
    (managed / "sub").mkdir()
    (managed / "sub" / "note.txt").write_text("note", encoding="utf-8")
    (history / "v1").write_text("old", encoding="utf-8")
    (vectors / "index").write_text("vec", encoding="utf-8")
    return managed, history, vectors, plugins


def _write_plugin_db(plugins, relative: str = "diem/diem.sqlite3"):
    path = plugins / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.execute("create table entries(date text primary key, body text)")
        conn.execute("insert into entries values ('2026-12-18', 'hello')")
    return path


def test_create_backup_copies_database_files_history_and_vectors(tmp_path):
    managed, history, vectors, plugins = _make_roots(tmp_path)
    destination = tmp_path / "backups"

    result = backup.create_backup(
        destination,
        managed_root=managed,
        history_root=history,
        vectors_root=vectors,
        plugins_root=plugins,
        pg_dump_runner=_fake_dump,
        schema_versions=("001", "002"),
    )

    assert result.path.parent == destination
    assert result.path.name.startswith("category-backup-")
    assert (result.path / backup.DUMP_NAME).read_bytes() == b"custom dump"
    assert (result.path / "files" / "paper.md").read_text(encoding="utf-8") == "hello"
    assert (result.path / "files" / "sub" / "note.txt").read_text(encoding="utf-8") == "note"
    assert (result.path / "history" / "v1").read_text(encoding="utf-8") == "old"
    assert (result.path / "vectors" / "index").read_text(encoding="utf-8") == "vec"
    assert result.file_count == 2
    assert result.history_count == 1
    assert result.vector_count == 1
    assert result.plugin_count == 0
    assert result.dump_bytes == len(b"custom dump")
    assert result.total_bytes > 0

    manifest = json.loads((result.path / backup.MANIFEST_NAME).read_text(encoding="utf-8"))
    assert manifest["format"] == backup.FORMAT_VERSION
    assert manifest["application"] == "category"
    assert manifest["schema_versions"] == ["001", "002"]
    assert manifest["counts"] == {"files": 2, "history": 1, "vectors": 1, "plugins": 0}
    assert "database.dump" in manifest["contents"]
    assert "plugins" not in manifest["contents"]


def test_create_backup_can_skip_history_and_vectors(tmp_path):
    managed, history, vectors, plugins = _make_roots(tmp_path)
    result = backup.create_backup(
        tmp_path / "backups",
        managed_root=managed,
        history_root=history,
        vectors_root=vectors,
        plugins_root=plugins,
        include_history=False,
        include_vectors=False,
        pg_dump_runner=_fake_dump,
        schema_versions=(),
    )

    assert not (result.path / "history").exists()
    assert not (result.path / "vectors").exists()
    assert result.history_count == 0
    assert result.vector_count == 0


def test_create_backup_can_skip_plugin_databases(tmp_path):
    managed, history, vectors, plugins = _make_roots(tmp_path)
    _write_plugin_db(plugins)
    result = backup.create_backup(
        tmp_path / "backups",
        managed_root=managed,
        history_root=history,
        vectors_root=vectors,
        plugins_root=plugins,
        include_plugins=False,
        pg_dump_runner=_fake_dump,
        schema_versions=(),
    )

    assert not (result.path / "plugins").exists()
    assert result.plugin_count == 0
    manifest = json.loads((result.path / backup.MANIFEST_NAME).read_text(encoding="utf-8"))
    assert manifest["plugin_databases"] == []
    assert manifest["counts"]["plugins"] == 0
    assert "plugins" not in manifest["contents"]


def test_create_backup_refuses_destination_inside_managed_root(tmp_path):
    managed, history, vectors, plugins = _make_roots(tmp_path)
    with pytest.raises(backup.BackupError):
        backup.create_backup(
            managed / "backups",
            managed_root=managed,
            history_root=history,
            vectors_root=vectors,
            plugins_root=plugins,
            pg_dump_runner=_fake_dump,
            schema_versions=(),
        )


def test_create_backup_refuses_destination_inside_plugin_root(tmp_path):
    managed, history, vectors, plugins = _make_roots(tmp_path)
    with pytest.raises(backup.BackupError):
        backup.create_backup(
            plugins / "backups",
            managed_root=managed,
            history_root=history,
            vectors_root=vectors,
            plugins_root=plugins,
            pg_dump_runner=_fake_dump,
            schema_versions=(),
        )


def test_create_backup_removes_staging_after_dump_failure(tmp_path):
    managed, history, vectors, plugins = _make_roots(tmp_path)
    destination = tmp_path / "backups"
    destination.mkdir()

    def fail(_dsn: str, _path):
        raise backup.BackupError("boom")

    with pytest.raises(backup.BackupError, match="boom"):
        backup.create_backup(
            destination,
            managed_root=managed,
            history_root=history,
            vectors_root=vectors,
            plugins_root=plugins,
            pg_dump_runner=fail,
            schema_versions=(),
        )

    assert list(destination.iterdir()) == []


def test_create_backup_snapshots_plugin_databases(tmp_path):
    managed, history, vectors, plugins = _make_roots(tmp_path)
    live = _write_plugin_db(plugins)
    writer = sqlite3.connect(live)
    try:
        writer.execute("pragma journal_mode=wal")
        writer.execute("pragma wal_autocheckpoint=0")
        writer.execute("insert into entries values ('2026-12-17', 'world')")
        writer.commit()
        result = backup.create_backup(
            tmp_path / "backups",
            managed_root=managed,
            history_root=history,
            vectors_root=vectors,
            plugins_root=plugins,
            pg_dump_runner=_fake_dump,
            schema_versions=(),
        )
    finally:
        writer.close()

    snapshot = result.path / "plugins" / "diem" / "diem.sqlite3"
    assert snapshot.is_file()
    with sqlite3.connect(snapshot) as conn:
        rows = conn.execute("select date, body from entries order by date").fetchall()
    assert rows == [("2026-12-17", "world"), ("2026-12-18", "hello")]

    manifest = json.loads((result.path / backup.MANIFEST_NAME).read_text(encoding="utf-8"))
    assert manifest["counts"]["plugins"] == 1
    assert "plugins" in manifest["contents"]
    entries = manifest["plugin_databases"]
    assert [entry["path"] for entry in entries] == ["diem/diem.sqlite3"]
    assert entries[0]["sha256"] == backup._sha256(snapshot)
    assert result.plugin_count == 1


def test_pg_dump_command_keeps_password_out_of_argv(tmp_path):
    command, env = backup._pg_dump_command(
        "postgresql://user:secret@db.example:5432/notes",
        tmp_path / "dump",
        "/usr/bin/pg_dump",
    )
    assert "secret" not in " ".join(command)
    assert env["PGPASSWORD"] == "secret"
    assert "--host" in command and "db.example" in command
    assert "--dbname" in command and "notes" in command
    assert "--file" not in command


def test_run_pg_dump_streams_stdout_to_destination(tmp_path, monkeypatch):
    destination = tmp_path / "dump"
    monkeypatch.setattr(backup.paths, "find_pg_dump", lambda: "/usr/bin/pg_dump")

    def fake_run(command, **kwargs):
        kwargs["stdout"].write(b"custom dump")
        return SimpleNamespace(returncode=0, stderr=b"")

    monkeypatch.setattr(backup.subprocess, "run", fake_run)
    backup._run_pg_dump("postgresql://user:secret@db.example/notes", destination)
    assert destination.read_bytes() == b"custom dump"


def test_verify_backup_detects_tampering(tmp_path):
    managed, history, vectors, plugins = _make_roots(tmp_path)
    result = backup.create_backup(
        tmp_path / "backups",
        managed_root=managed,
        history_root=history,
        vectors_root=vectors,
        plugins_root=plugins,
        pg_dump_runner=_fake_dump,
        schema_versions=(),
    )
    (result.path / backup.DUMP_NAME).write_bytes(b"tampered")
    with pytest.raises(backup.BackupError, match="校验"):
        backup.verify_backup(result.path)


def test_verify_backup_detects_plugin_tampering(tmp_path):
    managed, history, vectors, plugins = _make_roots(tmp_path)
    _write_plugin_db(plugins)
    result = backup.create_backup(
        tmp_path / "backups",
        managed_root=managed,
        history_root=history,
        vectors_root=vectors,
        plugins_root=plugins,
        pg_dump_runner=_fake_dump,
        schema_versions=(),
    )
    (result.path / "plugins" / "diem" / "diem.sqlite3").write_bytes(b"tampered")
    with pytest.raises(backup.BackupError, match="插件数据库"):
        backup.verify_backup(result.path)


def test_restore_backup_replaces_files_and_calls_pg_restore(tmp_path):
    managed, history, vectors, plugins = _make_roots(tmp_path)
    result = backup.create_backup(
        tmp_path / "backups",
        managed_root=managed,
        history_root=history,
        vectors_root=vectors,
        plugins_root=plugins,
        pg_dump_runner=_fake_dump,
        schema_versions=(),
    )

    # Dirty the current library with an extra file; restore must remove it.
    (managed / "extra.md").write_text("extra", encoding="utf-8")
    (vectors / "stale").write_text("stale", encoding="utf-8")
    calls: list[tuple[str, str]] = []

    restored = backup.restore_backup(
        result.path,
        dsn="postgresql://u:secret@db.example/notes",
        managed_root=managed,
        history_root=history,
        vectors_root=vectors,
        plugins_root=plugins,
        pg_restore_runner=lambda dsn, path: calls.append((dsn, path.name)),
    )

    assert calls == [("postgresql://u:secret@db.example/notes", "database.dump")]
    assert restored.database_restored
    assert restored.files_restored
    assert not (managed / "extra.md").exists()
    assert (managed / "paper.md").read_text(encoding="utf-8") == "hello"
    assert (managed / "sub" / "note.txt").exists()
    assert not (vectors / "stale").exists()
    assert (vectors / "index").read_text(encoding="utf-8") == "vec"


def test_restore_backup_restores_plugin_databases(tmp_path):
    managed, history, vectors, plugins = _make_roots(tmp_path)
    live = _write_plugin_db(plugins)
    result = backup.create_backup(
        tmp_path / "backups",
        managed_root=managed,
        history_root=history,
        vectors_root=vectors,
        plugins_root=plugins,
        pg_dump_runner=_fake_dump,
        schema_versions=(),
    )
    with sqlite3.connect(live) as conn:
        conn.execute("update entries set body = 'changed'")
    extra = _write_plugin_db(plugins, "other/other.sqlite3")
    stale_wal = live.with_name(live.name + "-wal")
    stale_wal.write_bytes(b"stale")
    stale_shm = live.with_name(live.name + "-shm")
    stale_shm.write_bytes(b"stale")

    restored = backup.restore_backup(
        result.path,
        managed_root=managed,
        history_root=history,
        vectors_root=vectors,
        plugins_root=plugins,
        pg_restore_runner=lambda _dsn, _path: None,
    )

    assert restored.plugins_restored
    with sqlite3.connect(live) as conn:
        rows = conn.execute("select date, body from entries").fetchall()
    assert rows == [("2026-12-18", "hello")]
    assert not stale_wal.exists()
    assert not stale_shm.exists()
    assert extra.exists()


def test_restore_request_roundtrip(tmp_path):
    config_file = tmp_path / "config" / "config.json"
    config_file.parent.mkdir()
    config_file.write_text("{}", encoding="utf-8")

    assert backup.read_restore_request(config_file) is None
    backup.write_restore_request(config_file, tmp_path / "snap")
    assert backup.read_restore_request(config_file) == (tmp_path / "snap").resolve()
    backup.clear_restore_request(config_file)
    assert backup.read_restore_request(config_file) is None


def test_pg_restore_command_keeps_password_out_of_argv(tmp_path):
    command, env = backup._pg_restore_command(
        "postgresql://user:secret@db.example:5432/notes",
        tmp_path / "dump",
        "/usr/bin/pg_restore",
    )
    assert "secret" not in " ".join(command)
    assert env["PGPASSWORD"] == "secret"
    assert "--dbname" in command and "notes" in command
    assert "--file" not in command
    assert "--single-transaction" in command
    assert command[-1] == str(tmp_path / "dump")


def test_restore_request_creates_missing_config_directory(tmp_path):
    config_file = tmp_path / "missing" / "nested" / "config.json"
    backup.write_restore_request(config_file, tmp_path / "snap")
    assert backup.read_restore_request(config_file) == (tmp_path / "snap").resolve()
