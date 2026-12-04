"""Renumber must snapshot before the transaction, just like clearing."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import pytest

from category_app import backup, operations


class Connection:
    def __init__(self) -> None:
        self.statements: list[tuple[str, object]] = []

    def execute(self, sql: str, params: object = None) -> None:
        self.statements.append((sql, params))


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


def _counts(monkeypatch):
    monkeypatch.setattr(
        operations.db,
        "one",
        lambda _conn, sql, _params=None: (
            {"n": 3, "maximum": 8}
            if "from category.file" in sql
            else {"n": 2, "maximum": 5}
        ),
    )
    monkeypatch.setattr(operations.db, "scalar", lambda *_args, **_kwargs: None)


def test_renumber_snapshots_before_transaction(tmp_path, monkeypatch):
    recorder = Recorder()
    snapshot = tmp_path / "backups" / "category-backup-test"
    snapshot.mkdir(parents=True)
    calls: list[dict[str, object]] = []

    def fake_backup(destination, **kwargs):
        calls.append({"destination": destination, **kwargs})
        return backup.BackupResult(snapshot, 1, 3, 0, 0, 1)

    monkeypatch.setattr(operations.backup, "create_backup", fake_backup)
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    _counts(monkeypatch)

    result = operations.renumber_ids(
        backup_parent=tmp_path / "backups",
        managed_root=tmp_path / "managed",
        history_root=tmp_path / "history",
        vectors_root=tmp_path / "vectors",
    )

    assert result.files == 3
    assert result.tags == 2
    assert result.safety_backup == snapshot
    assert calls and calls[0]["destination"] == tmp_path / "backups"
    assert calls[0]["managed_root"] == tmp_path / "managed"
    assert recorder.entered == recorder.exited == 1


def test_renumber_backup_failure_does_not_start_transaction(tmp_path, monkeypatch):
    recorder = Recorder()

    def fail_backup(*_args, **_kwargs):
        raise backup.BackupError("pg_dump failed")

    monkeypatch.setattr(operations.backup, "create_backup", fail_backup)
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    _counts(monkeypatch)

    with pytest.raises(backup.BackupError, match="pg_dump failed"):
        operations.renumber_ids(backup_parent=tmp_path / "backups")

    assert recorder.entered == 0
    assert recorder.conn.statements == []


def test_renumber_can_skip_backup_for_test_harness(tmp_path, monkeypatch):
    recorder = Recorder()
    monkeypatch.setattr(
        operations.backup,
        "create_backup",
        lambda *_args, **_kwargs: pytest.fail("backup should be skipped"),
    )
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    _counts(monkeypatch)

    result = operations.renumber_ids(create_safety_backup=False)

    assert result.safety_backup is None
    assert recorder.entered == recorder.exited == 1
