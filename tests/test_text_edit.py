"""Text editing helpers and web save semantics without a real database."""

from __future__ import annotations

import hashlib
import os
import stat
from contextlib import contextmanager

import pytest

from category_app import history, operations, text_edit


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize(
    ("rel_path", "mime", "expected"),
    [
        ("notes/a.md", "text/markdown", True),
        ("notes/a.txt", "", True),
        ("notes/a.json", "application/json", True),
        ("notes/a.yaml", None, True),
        ("notes/a.multae", None, False),
        ("images/a.png", "", False),
        ("images/a.svg", "image/svg+xml", False),
        ("docs/a.pdf", "application/pdf", False),
        ("blobs/a.bin", "application/octet-stream", False),
    ],
)
def test_is_editable_text_recognizes_text_and_rejects_special_files(
    rel_path, mime, expected
):
    assert text_edit.is_editable_text({"rel_path": rel_path, "mime": mime}) is expected


def test_normalize_newlines_and_self_reference_detection():
    assert text_edit.normalize_newlines("a\r\nb\rc\n") == "a\nb\nc\n"
    assert text_edit.self_reference_ids(
        "{{category:3}} {{file:7}} {{category:3}} {{category:8}}", 3
    ) == [3]
    assert text_edit.self_reference_ids("{{file:3}}", 3) == []


def test_read_text_returns_normalized_view_and_raw_revision(tmp_path):
    note = tmp_path / "note.md"
    raw = b"# Title\r\n\r\nbody\r\n"
    note.write_bytes(raw)

    content, digest, size = text_edit.read_text(note)

    assert content == "# Title\n\nbody\n"
    assert digest == _sha(raw)
    assert size == len(raw)


def test_read_text_reports_encoding_and_size_failures(tmp_path, monkeypatch):
    invalid = tmp_path / "invalid.md"
    invalid.write_bytes(b"\xff\xfe")
    with pytest.raises(text_edit.TextEncodingError, match="UTF-8"):
        text_edit.read_text(invalid)

    big = tmp_path / "big.txt"
    big.write_bytes(b"abcd")
    monkeypatch.setattr(text_edit, "MAX_TEXT_BYTES", 3)
    with pytest.raises(text_edit.TextFileTooLargeError, match="超过 8 MB"):
        text_edit.read_text(big)


def test_write_text_is_atomic_and_preserves_mode(tmp_path):
    note = tmp_path / "note.md"
    note.write_bytes(b"old")
    os.chmod(note, 0o640)

    digest, size = text_edit.write_text(note, "one\r\ntwo\rthree")

    expected = b"one\ntwo\nthree"
    assert note.read_bytes() == expected
    assert digest == _sha(expected)
    assert size == len(expected)
    assert stat.S_IMODE(note.stat().st_mode) == 0o640
    assert sorted(item.name for item in tmp_path.iterdir()) == ["note.md"]


def test_write_text_rejects_oversized_content_without_creating_temp(
    tmp_path, monkeypatch
):
    note = tmp_path / "note.md"
    note.write_bytes(b"old")
    monkeypatch.setattr(text_edit, "MAX_TEXT_BYTES", 4)

    with pytest.raises(text_edit.TextFileTooLargeError, match="在线保存"):
        text_edit.write_text(note, "12345")

    assert note.read_bytes() == b"old"
    assert sorted(item.name for item in tmp_path.iterdir()) == ["note.md"]


@contextmanager
def _fake_connection():
    yield object()


def _install_target(monkeypatch, tmp_path, *, raw: bytes = b"old\n", mime="text/markdown"):
    path = tmp_path / "note.md"
    path.write_bytes(raw)
    row = {
        "file_id": 1,
        "title": "Note",
        "original_name": "note.md",
        "rel_path": "note.md",
        "mime": mime,
        "root_key": str(tmp_path),
    }
    page = {"file": row, "tags": [], "edges_out": [], "edges_in": []}
    monkeypatch.setattr(operations.db, "connect", _fake_connection)
    monkeypatch.setattr(
        operations.service,
        "file_page",
        lambda _conn, file_id: page if file_id == 1 else None,
    )
    return path, row, page


def test_read_text_edit_returns_row_content_and_revision(tmp_path, monkeypatch):
    raw = b"# Note\r\nbody\r\n"
    path, row, _page = _install_target(monkeypatch, tmp_path, raw=raw)

    result = operations.read_text_edit(1)

    assert result["file"] is row
    assert result["content"] == "# Note\nbody\n"
    assert result["sha256"] == _sha(raw)
    assert result["size"] == len(raw)
    assert path.is_file()


def test_read_text_edit_reports_missing_unsupported_and_moved_files(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(operations.db, "connect", _fake_connection)
    monkeypatch.setattr(operations.service, "file_page", lambda _conn, _fid: None)
    with pytest.raises(FileNotFoundError, match="未找到文件"):
        operations.read_text_edit(1)

    path, _row, page = _install_target(monkeypatch, tmp_path)
    path.unlink()
    with pytest.raises(FileNotFoundError, match="文件不存在或已被移动"):
        operations.read_text_edit(1)

    page["file"]["mime"] = "image/png"
    path.write_bytes(b"\x89PNG")
    with pytest.raises(text_edit.NotEditableError):
        operations.read_text_edit(1)


def test_save_text_edit_snapshots_old_content_and_writes_new_text(
    tmp_path, monkeypatch
):
    raw = b"old\r\n"
    path, row, _page = _install_target(monkeypatch, tmp_path, raw=raw)
    history_root = tmp_path / "history"
    monkeypatch.setenv("CATEGORY_HISTORY_DIR", str(history_root))

    result = operations.save_text_edit(
        1, "new\r\n", _sha(raw), max_versions=5, max_days=7
    )

    assert result == {
        "file": row,
        "sha256": _sha(b"new\n"),
        "size": 4,
        "changed": True,
        "snapshot": True,
    }
    assert path.read_bytes() == b"new\n"
    store = history.HistoryStore(history_root)
    entries = store.versions(path)
    assert len(entries) == 1
    assert store.read(path, entries[0]["hash"]) == b"old\n"


def test_save_text_edit_conflict_keeps_current_file(tmp_path, monkeypatch):
    raw = b"current\n"
    path, _row, _page = _install_target(monkeypatch, tmp_path, raw=raw)
    monkeypatch.setenv("CATEGORY_HISTORY_DIR", str(tmp_path / "history"))

    with pytest.raises(text_edit.TextConflictError, match="已被修改"):
        operations.save_text_edit(
            1, "new\n", "0" * 64, max_versions=5, max_days=7
        )

    assert path.read_bytes() == raw
    assert not (tmp_path / "history").exists()


def test_save_text_edit_noop_does_not_snapshot_or_rewrite(tmp_path, monkeypatch):
    raw = b"same\n"
    path, _row, _page = _install_target(monkeypatch, tmp_path, raw=raw)
    monkeypatch.setenv("CATEGORY_HISTORY_DIR", str(tmp_path / "history"))

    result = operations.save_text_edit(
        1, "same\r\n", _sha(raw), max_versions=5, max_days=7
    )

    assert result["changed"] is False
    assert result["snapshot"] is False
    assert result["sha256"] == _sha(raw)
    assert path.read_bytes() == raw
    assert not (tmp_path / "history").exists()


def test_save_text_edit_rejects_self_reference_and_bad_payloads(tmp_path, monkeypatch):
    raw = b"old\n"
    path, _row, _page = _install_target(monkeypatch, tmp_path, raw=raw)
    monkeypatch.setenv("CATEGORY_HISTORY_DIR", str(tmp_path / "history"))

    with pytest.raises(text_edit.SelfReferenceError, match=r"category:1"):
        operations.save_text_edit(
            1, "See {{category:1}}\n", _sha(raw), max_versions=5, max_days=7
        )
    assert path.read_bytes() == raw

    with pytest.raises(text_edit.TextValidationError, match="content"):
        operations.save_text_edit(1, None, _sha(raw))
    with pytest.raises(text_edit.TextValidationError, match="base_sha256"):
        operations.save_text_edit(1, "new", "abc")
    with pytest.raises(text_edit.TextValidationError, match="base_sha256"):
        operations.save_text_edit(1, "new", f"{'a' * 62}__")


def test_save_text_edit_never_blocks_a_save_on_snapshot_failure(tmp_path, monkeypatch):
    raw = b"old\n"
    path, _row, _page = _install_target(monkeypatch, tmp_path, raw=raw)

    def broken_snapshot(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(operations.history.HistoryStore, "snapshot", broken_snapshot)

    result = operations.save_text_edit(
        1, "new\n", _sha(raw), max_versions=5, max_days=7
    )

    assert result["changed"] is True
    assert result["snapshot"] is False
    assert path.read_bytes() == b"new\n"


def test_save_text_edit_reports_encoding_and_size_failures(tmp_path, monkeypatch):
    path, _row, _page = _install_target(monkeypatch, tmp_path, raw=b"\xff")
    with pytest.raises(text_edit.TextEncodingError, match="UTF-8"):
        operations.save_text_edit(
            1, "new\n", "0" * 64, max_versions=5, max_days=7
        )
    path.write_bytes(b"abcd")
    monkeypatch.setattr(text_edit, "MAX_TEXT_BYTES", 4)
    with pytest.raises(text_edit.TextFileTooLargeError, match="在线保存"):
        operations.save_text_edit(
            1, "12345", "0" * 64, max_versions=5, max_days=7
        )
    assert path.read_bytes() == b"abcd"
