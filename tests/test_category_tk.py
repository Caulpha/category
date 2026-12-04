from __future__ import annotations

from pathlib import Path

import pytest

from category_tk import app as tk_app
from category_tk.library import relation_view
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


def test_relation_view_marks_outgoing_and_incoming_edges() -> None:
    row = {
        "other_id": 42,
        "other_name": "note.md",
        "other_path": "notes/note.md",
        "rel_name": "references",
    }
    assert relation_view(row, False) == ("→", "references", "note.md")
    assert relation_view(row, True) == ("←", "references", "note.md")


def test_relation_view_falls_back_to_path_then_id() -> None:
    assert relation_view(
        {"other_id": 7, "other_path": "a/b.md", "rel_name": "mentions"}, False
    )[2] == "a/b.md"
    assert relation_view({"other_id": 7, "rel_name": "mentions"}, True)[2] == "#7"


def test_refresh_relations_records_both_directions(monkeypatch) -> None:
    class Tree:
        def __init__(self) -> None:
            self.rows = []

        def delete(self, *items) -> None:
            self.rows.clear()

        def get_children(self):
            return ()

        def insert(self, parent, index, *, iid, values) -> None:
            self.rows.append((iid, values))

    class Hint:
        def __init__(self) -> None:
            self.text = ""

        def configure(self, *, text: str) -> None:
            self.text = text

    page = {
        "edges_out": [
            {
                "rel": 2,
                "rel_name": "references",
                "other_id": 9,
                "other_name": "b.md",
                "other_path": "b.md",
                "other_root": "/root",
            }
        ],
        "edges_in": [
            {
                "rel": 2,
                "rel_name": "references",
                "other_id": 3,
                "other_name": "a.md",
                "other_path": "a.md",
                "other_root": "/root",
            }
        ],
    }
    monkeypatch.setattr(tk_app.service, "file_page", lambda conn, file_id: page)
    app = object.__new__(tk_app.TkApp)
    app.conn = object()
    app.current_path = Path("current.md")
    app.current_file_id = 5
    app.relation_tree = Tree()
    app.relation_hint = Hint()
    app._relation_rows = {}
    app._refresh_relations()
    assert app.relation_tree.rows == [
        ("rel0", ("→", "references", "b.md")),
        ("rel1", ("←", "references", "a.md")),
    ]
    assert app._relation_rows["rel0"]["src"] == 5
    assert app._relation_rows["rel0"]["dst"] == 9
    assert app._relation_rows["rel1"]["src"] == 3
    assert app._relation_rows["rel1"]["dst"] == 5
    assert "出边 1" in app.relation_hint.text


def test_validate_file_name_accepts_plain_names() -> None:
    from category_tk.library import validate_file_name

    assert validate_file_name("note.md") == "note.md"


def test_validate_file_name_rejects_paths_and_empty_names() -> None:
    from category_tk.library import validate_file_name

    for bad in ("", "  ", ".", "..", "a/b.md", r"a\b.md"):
        try:
            validate_file_name(bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted invalid name: {bad!r}")


def test_validate_file_name_rejects_windows_reserved_characters() -> None:
    from category_tk.library import validate_file_name

    for bad in ('a:b.md', 'a?b.md', 'a*b.md', 'a"b.md', 'a<b.md', 'a>b.md', 'a|b.md'):
        try:
            validate_file_name(bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted invalid name: {bad!r}")


def test_import_file_copies_bytes_and_avoids_collisions(tmp_path) -> None:
    from category_tk.model import import_file

    source = tmp_path / "notes.md"
    source.write_text("# imported\n", encoding="utf-8")
    managed = tmp_path / "managed"
    first = import_file(source, managed)
    assert first.read_text(encoding="utf-8") == "# imported\n"
    assert first.parent == managed
    source.write_text("# changed\n", encoding="utf-8")
    second = import_file(source, managed)
    assert first != second
    assert second.name == "notes (2).md"
    assert second.read_text(encoding="utf-8") == "# changed\n"


def test_import_file_rejects_directories(tmp_path) -> None:
    from category_tk.model import PreviewError, import_file

    try:
        import_file(tmp_path, tmp_path / "managed")
    except PreviewError:
        pass
    else:
        raise AssertionError("imported a directory")
