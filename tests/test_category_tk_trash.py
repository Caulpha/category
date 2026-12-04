"""Tests for the Tk frontend's platform trash helper."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from category_tk.trash import TrashError, move_to_trash


pytestmark = pytest.mark.skipif(os.name == "nt", reason="freedesktop trash tests")


def test_move_to_trash_writes_info(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = tmp_path / "data"
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    source = tmp_path / "notes.txt"
    source.write_text("hello", encoding="utf-8")

    target = move_to_trash(source)

    assert target is not None
    assert not source.exists()
    assert target.read_text(encoding="utf-8") == "hello"
    assert target.parent == data / "Trash" / "files"
    info = data / "Trash" / "info" / f"{target.name}.trashinfo"
    text = info.read_text(encoding="utf-8")
    assert text.startswith("[Trash Info]\n")
    assert "Path=" in text
    assert "DeletionDate=" in text


def test_move_to_trash_keeps_both_colliding_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    first = tmp_path / "one" / "same.txt"
    second = tmp_path / "two" / "same.txt"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_text("one", encoding="utf-8")
    second.write_text("two", encoding="utf-8")

    first_target = move_to_trash(first)
    second_target = move_to_trash(second)

    assert first_target is not None and second_target is not None
    assert first_target != second_target
    assert first_target.read_text(encoding="utf-8") == "one"
    assert second_target.read_text(encoding="utf-8") == "two"


def test_move_to_trash_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        move_to_trash(tmp_path / "missing.txt")
