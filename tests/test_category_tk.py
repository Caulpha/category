from __future__ import annotations

from pathlib import Path

import pytest

from category_tk import app as tk_app
from category_tk.model import (
    PreviewError,
    atomic_write_text,
    decode_text,
    format_size,
    root_paths,
    scan_dir,
)


def test_decode_text_rejects_binary() -> None:
    with pytest.raises(PreviewError):
        decode_text(b"a\x00b")


def test_decode_text_rejects_non_utf8() -> None:
    with pytest.raises(PreviewError):
        decode_text(b"\xff\xfe")


def test_atomic_write_text_replaces_content(tmp_path: Path) -> None:
    path = tmp_path / "note.md"
    path.write_text("old", encoding="utf-8")
    atomic_write_text(path, "new\nbody")
    assert path.read_text(encoding="utf-8") == "new\nbody"


def test_scan_dir_orders_dirs_and_skips_default(tmp_path: Path) -> None:
    managed = tmp_path / "file"
    managed.mkdir()
    (managed / "default").mkdir()
    (managed / "b.md").write_text("b", encoding="utf-8")
    (managed / "a").mkdir()
    rows = scan_dir(managed, managed_root=managed)
    assert [row["name"] for row in rows] == ["a", "b.md"]
    assert rows[0]["is_dir"] is True


def test_root_paths_deduplicates(tmp_path: Path) -> None:
    managed = tmp_path / "file"
    managed.mkdir()
    roots = root_paths(managed, [str(managed), str(tmp_path)])
    assert roots[0] == managed.resolve()
    assert roots.count(managed.resolve()) == 1
    assert tmp_path.resolve() in roots


def test_tk_app_import_is_lazy() -> None:
    # Importing the module must not require Tkinter; only launch does.
    assert tk_app.tk is None
    assert callable(tk_app.main)


def test_format_size() -> None:
    assert format_size(512) == "512 B"
    assert format_size(2048) == "2.0 KB"
    assert format_size(None) == ""


def test_rollback_quietly_swallows_a_dropped_connection() -> None:
    app = object.__new__(tk_app.TkApp)

    class DroppedConnection:
        closed = True

        def rollback(self) -> None:
            raise RuntimeError("connection is closed")

    app.conn = DroppedConnection()
    app._rollback_quietly()
