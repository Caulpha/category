"""Clearing the library is one operation: snapshot, truncate, then files."""

from __future__ import annotations

from contextlib import contextmanager

import pytest

from category_app import backup, operations


class Connection:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, sql: str) -> None:
        self.statements.append(sql)


class Recorder:
    def __init__(self) -> None:
        self.entered = 0
        self.exited = 0
        self.conn = Connection()

    @contextmanager
    def transaction(self):
        self.entered += 1
        try:
            yield self.conn
        finally:
            self.exited += 1


def _roots(tmp_path):
    managed = tmp_path / "file"
    (managed / "default").mkdir(parents=True)
    (managed / "default" / "unfiled.md").write_text("x", encoding="utf-8")
    (managed / "keep.txt").write_text("x", encoding="utf-8")
    (managed / "nested").mkdir()
    (managed / "nested" / "old.md").write_text("x", encoding="utf-8")
    history = tmp_path / "history"
    history.mkdir()
    (history / "old.json").write_text("{}", encoding="utf-8")
    vectors = tmp_path / "vectors"
    vectors.mkdir()
    (vectors / "old.lance").write_text("x", encoding="utf-8")
    return managed, history, vectors


def test_clear_library_snapshots_then_empties_database_files_and_default(tmp_path, monkeypatch):
    managed, history, vectors = _roots(tmp_path)
    recorder = Recorder()
    snapshot = tmp_path / "backup" / "category-backup-test"
    snapshot.mkdir(parents=True)
    calls: list[dict[str, object]] = []

    def fake_backup(destination, **kwargs):
        calls.append({"destination": destination, **kwargs})
        return backup.BackupResult(snapshot, 1, 1, 1, 1, 1)

    monkeypatch.setattr(operations.backup, "create_backup", fake_backup)
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(
        operations.service,
        "library_counts",
        lambda _conn: {"files": 2, "tags": 3, "relations": 4},
    )

    result = operations.clear_library(
        backup_parent=tmp_path / "backups",
        managed_root=managed,
        history_root=history,
        vectors_root=vectors,
    )

    assert result.safety_backup == snapshot
    assert (result.files, result.tags, result.relations) == (2, 3, 4)
    assert calls and calls[0]["destination"] == tmp_path / "backups"
    assert recorder.entered == recorder.exited == 1
    assert len(recorder.conn.statements) == 1
    assert recorder.conn.statements[0].startswith("truncate category.file")
    assert "restart identity cascade" in recorder.conn.statements[0]
    assert (managed / "default").is_dir()
    assert list((managed / "default").iterdir()) == []
    assert not (managed / "keep.txt").exists()
    assert not (managed / "nested").exists()
    assert list(history.iterdir()) == []
    assert list(vectors.iterdir()) == []


def test_clear_library_does_not_touch_anything_when_backup_fails(tmp_path, monkeypatch):
    managed, history, vectors = _roots(tmp_path)
    recorder = Recorder()

    def fail_backup(*_args, **_kwargs):
        raise backup.BackupError("pg_dump failed")

    monkeypatch.setattr(operations.backup, "create_backup", fail_backup)
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)

    with pytest.raises(backup.BackupError):
        operations.clear_library(
            backup_parent=tmp_path / "backups",
            managed_root=managed,
            history_root=history,
            vectors_root=vectors,
        )

    assert recorder.entered == 0
    assert (managed / "keep.txt").exists()
    assert (history / "old.json").exists()
    assert (vectors / "old.lance").exists()


def test_clear_library_keeps_files_when_transaction_fails(tmp_path, monkeypatch):
    managed, history, vectors = _roots(tmp_path)
    recorder = Recorder()
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()

    monkeypatch.setattr(
        operations.backup,
        "create_backup",
        lambda *_args, **_kwargs: backup.BackupResult(snapshot, 1, 1, 1, 1, 1),
    )
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(
        operations.service,
        "library_counts",
        lambda _conn: {"files": 1, "tags": 1, "relations": 1},
    )

    @contextmanager
    def failing_transaction():
        recorder.entered += 1
        raise RuntimeError("truncate failed")
        yield  # pragma: no cover

    monkeypatch.setattr(operations.writes, "transaction", failing_transaction)

    with pytest.raises(RuntimeError):
        operations.clear_library(
            backup_parent=tmp_path / "backups",
            managed_root=managed,
            history_root=history,
            vectors_root=vectors,
        )

    assert (managed / "keep.txt").exists()
    assert (history / "old.json").exists()
    assert (vectors / "old.lance").exists()
