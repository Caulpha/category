"""UI-flow tests for delete-to-trash in the Tk frontend."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from category_tk import app as tk_app


class _Text:
    state = "normal"

    def configure(self, **_kwargs: Any) -> None:
        pass

    def delete(self, *_args: Any) -> None:
        self.value = ""

    def edit_modified(self, _value: bool) -> None:
        pass

    def edit_reset(self) -> None:
        pass


class _Label:
    def configure(self, **_kwargs: Any) -> None:
        pass


class _Tabs:
    def select(self, _index: int) -> None:
        pass


class _MessageBox:
    @staticmethod
    def askyesno(*_args: Any, **_kwargs: Any) -> bool:
        return True

    @staticmethod
    def showerror(*_args: Any, **_kwargs: Any) -> None:
        pass


class _Conn:
    def __init__(self) -> None:
        self.committed = False
        self.rolled_back = False

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True


def _fake_app(path: Path, conn: _Conn) -> Any:
    app = object.__new__(tk_app.TkApp)
    app.root = object()
    app.current_path = path
    app.current_file_id = 7
    app.dirty = False
    app.conn = conn
    app.multae_preview = None
    app.text = _Text()
    app.path_label = _Label()
    app.editor_tabs = _Tabs()
    app._clear_multae_media = lambda: None
    app._update_title = lambda: None
    app.refresh = lambda: None
    app._refresh_current_tags = lambda: None
    app._refresh_relations = lambda: None
    app._refresh_preview = lambda: None
    app._lookup_file_id = lambda _path: 7
    app.status = ""
    app._set_status = lambda message, error=False: setattr(app, "status", message)
    return app


def test_delete_current_moves_to_trash_and_unregisters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "note.md"
    source.write_text("body", encoding="utf-8")
    conn = _Conn()
    app = _fake_app(source, conn)
    trashed: list[Path] = []
    unregistered: list[int] = []
    monkeypatch.setattr(tk_app, "move_to_trash", lambda path: trashed.append(path))
    monkeypatch.setattr(
        tk_app.actions,
        "unregister_file",
        lambda _conn, file_id: unregistered.append(file_id),
    )
    monkeypatch.setattr(tk_app, "messagebox", _MessageBox)

    app._delete_current()

    assert trashed == [source]
    assert unregistered == [7]
    assert conn.committed
    assert app.current_path is None
    assert app.current_file_id is None
    assert "回收站" in app.status


def test_delete_current_keeps_state_when_trash_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "note.md"
    source.write_text("body", encoding="utf-8")
    conn = _Conn()
    app = _fake_app(source, conn)
    unregistered: list[int] = []

    def fail(_path: Path) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(tk_app, "move_to_trash", fail)
    monkeypatch.setattr(
        tk_app.actions,
        "unregister_file",
        lambda _conn, file_id: unregistered.append(file_id),
    )
    monkeypatch.setattr(tk_app, "messagebox", _MessageBox)

    app._delete_current()

    assert app.current_path == source
    assert app.current_file_id == 7
    assert unregistered == []
    assert "删除失败" in app.status
