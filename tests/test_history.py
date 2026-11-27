from __future__ import annotations

import os
from pathlib import Path

from category_app.history import HistoryStore


def _replace(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def test_snapshot_prefers_hardlink_and_prunes(tmp_path: Path) -> None:
    target = tmp_path / "note.multae"
    target.write_bytes(b"first")
    store = HistoryStore(tmp_path / "history")

    assert store.snapshot_file(target, now=1000, max_versions=1, max_days=7)
    version = store.file_versions(target)[0]
    snapshot = store.file_snapshot_path(target, version["name"])
    assert snapshot.read_bytes() == b"first"
    assert snapshot.stat().st_ino == target.stat().st_ino

    # The same inode has not changed, so no duplicate snapshot is created.
    assert not store.snapshot_file(target, now=1001, max_versions=1, max_days=7)

    _replace(target, b"second")
    assert store.snapshot_file(target, now=2000, max_versions=1, max_days=7)
    versions = store.file_versions(target)
    assert len(versions) == 1
    assert store.file_snapshot_path(target, versions[0]["name"]).read_bytes() == b"second"
