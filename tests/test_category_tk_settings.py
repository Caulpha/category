"""Tests for the Tk settings dialog and real-root editing."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from category_tk import app as tk_app


class _Listbox:
    def __init__(self, values: list[str] | None = None) -> None:
        self.values = list(values or [])
        self.selection: tuple[int, ...] = ()

    def get(self, _start: int, _end: str) -> tuple[str, ...]:
        return tuple(self.values)

    def insert(self, _index: str, value: str) -> None:
        self.values.append(value)

    def delete(self, index: int) -> None:
        del self.values[index]

    def curselection(self) -> tuple[int, ...]:
        return self.selection


class _Window:
    def __init__(self) -> None:
        self.destroyed = False

    def destroy(self) -> None:
        self.destroyed = True


class _FileDialog:
    selected: str | None = None

    @classmethod
    def askdirectory(cls, **_kwargs: Any) -> str | None:
        return cls.selected


class _MessageBox:
    errors: list[str] = []
    infos: list[str] = []

    @classmethod
    def showerror(cls, _title: str, text: str, **_kwargs: Any) -> None:
        cls.errors.append(text)

    @classmethod
    def showinfo(cls, _title: str, text: str, **_kwargs: Any) -> None:
        cls.infos.append(text)


class _Config:
    def __init__(self) -> None:
        self.data: dict[str, Any] = {"real_roots": []}
        self.saved = False

    def save(self) -> None:
        self.saved = True


def _fake_app(listbox: _Listbox, config: _Config) -> Any:
    app = object.__new__(tk_app.TkApp)
    app.config = config
    app._settings_list = listbox
    app._settings_window = _Window()
    app.managed_root = Path("/managed")
    app.current_path = None
    app.status = ""
    app._set_status = lambda message, error=False: setattr(app, "status", message)
    app.refresh = lambda: setattr(app, "refreshed", True)
    app._refresh_current_tags = lambda: None
    app._refresh_relations = lambda: None
    return app


def test_add_real_root_appends_resolved_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _fake_app(_Listbox(), _Config())
    _FileDialog.selected = str(tmp_path)
    monkeypatch.setattr(tk_app, "filedialog", _FileDialog)

    app._add_real_root()

    assert app._settings_list.values == [str(tmp_path.resolve())]


def test_add_real_root_ignores_duplicates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _fake_app(_Listbox([str(tmp_path.resolve())]), _Config())
    _FileDialog.selected = str(tmp_path)
    monkeypatch.setattr(tk_app, "filedialog", _FileDialog)

    app._add_real_root()

    assert app._settings_list.values == [str(tmp_path.resolve())]
    assert "已经挂载" in app.status


def test_remove_real_root_removes_selected_rows() -> None:
    app = _fake_app(_Listbox(["/a", "/b"]), _Config())
    app._settings_list.selection = (0,)

    app._remove_real_root()

    assert app._settings_list.values == ["/b"]


def test_save_settings_persists_and_refreshes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = _Config()
    app = _fake_app(_Listbox([str(tmp_path)]), config)
    window = app._settings_window
    roots: list[Path] = []
    monkeypatch.setattr(tk_app, "root_paths", lambda managed, real: roots.append((managed, real)) or [managed])

    app._save_settings()

    assert config.saved is True
    assert config.data["real_roots"] == [str(tmp_path)]
    assert roots and roots[0][1] == [str(tmp_path)]
    assert app.refreshed is True
    assert window.destroyed is True
    assert app._settings_window is None


def test_save_settings_reports_config_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = _Config()
    app = _fake_app(_Listbox([str(tmp_path)]), config)
    _MessageBox.errors = []
    monkeypatch.setattr(tk_app, "messagebox", _MessageBox)

    def fail() -> None:
        raise OSError("disk full")

    config.save = fail
    app._save_settings()

    assert _MessageBox.errors == ["disk full"]
    assert app._settings_window is not None
