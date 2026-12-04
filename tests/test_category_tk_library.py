from pathlib import Path

from category_tk.library import file_path, path_identity


def test_path_identity_uses_most_specific_root(tmp_path: Path) -> None:
    root = tmp_path / "files"
    nested = root / "nested"
    nested.mkdir(parents=True)
    target = nested / "note.md"
    target.write_text("x", encoding="utf-8")

    assert path_identity(target, [root]) == (root.resolve(), "nested/note.md")
    assert path_identity(target, [root, nested]) == (nested.resolve(), "note.md")


def test_path_identity_rejects_outside_paths(tmp_path: Path) -> None:
    root = tmp_path / "files"
    root.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("x", encoding="utf-8")

    assert path_identity(outside, [root]) is None


def test_file_path_round_trips_database_fields(tmp_path: Path) -> None:
    root = tmp_path / "files"
    assert file_path(root, "nested/note.md") == root / "nested" / "note.md"
