from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from category_app import file_actions
from category_app.file_actions import FileActionsMixin


class _Dummy(FileActionsMixin):
    def __init__(self) -> None:
        self.config = SimpleNamespace(new_file_format="md")

    def _root_for(self, path: Path) -> Path:
        return path.parent

    def _run_operation(self, operation, success=None) -> bool:
        operation()
        return True


def test_create_file_reports_created_id(tmp_path: Path, monkeypatch) -> None:
    dummy = _Dummy()
    monkeypatch.setattr(
        file_actions.operations, "register_file", lambda **_kwargs: 91
    )
    created: list[tuple[int, str]] = []
    dummy._create_file(tmp_path, "note", on_created=lambda fid, name: created.append((fid, name)))
    assert (tmp_path / "note.md").exists()
    assert created == [(91, "note.md")]
