"""Tests for scheduling and applying database restores from the Tk frontend."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from category_tk import app as tk_app


class _Root:
    def __init__(self) -> None:
        self.title_value = ""
        self.destroyed = False

    def title(self, value: str) -> None:
        self.title_value = value

    def update_idletasks(self) -> None:
        pass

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
    answer = True

    @classmethod
    def showerror(cls, _title: str, text: str, **_kwargs: Any) -> None:
        cls.errors.append(text)

    @classmethod
    def showinfo(cls, _title: str, text: str, **_kwargs: Any) -> None:
        cls.infos.append(text)

    @classmethod
    def askyesno(cls, _title: str, _text: str, **_kwargs: Any) -> bool:
        return cls.answer


class _Conn:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _fake_app() -> Any:
    app = object.__new__(tk_app.TkApp)
    app.root = _Root()
    app.conn = _Conn()
    app.restored_from = None
    app.status = ""
    app._set_status = lambda message, error=False: (
        setattr(app, "status", message),
        setattr(app, "error", error),
    )
    return app


def test_restore_backup_schedules_request_and_exits(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _fake_app()
    source = tmp_path / "backup"
    source.mkdir()
    _FileDialog.selected = str(source)
    _MessageBox.errors = []
    _MessageBox.answer = True
    written: list[tuple[Path, Path]] = []
    monkeypatch.setattr(tk_app, "filedialog", _FileDialog)
    monkeypatch.setattr(tk_app, "messagebox", _MessageBox)
    monkeypatch.setattr(tk_app.backup, "verify_backup", lambda _path: {"contents": ["database.dump", "files"]})
    monkeypatch.setattr(
        tk_app.backup,
        "write_restore_request",
        lambda config_file, backup_dir: written.append((Path(config_file), Path(backup_dir))),
    )
    monkeypatch.setattr(tk_app.config_module, "config_path", lambda: tmp_path / "config.json")

    app._restore_backup()

    assert written and written[0][1] == source
    assert app.root.destroyed is True
    assert app.conn is None
    assert _MessageBox.errors == []


def test_restore_backup_can_be_cancelled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _fake_app()
    _FileDialog.selected = str(tmp_path)
    _MessageBox.errors = []
    _MessageBox.answer = False
    written: list[Path] = []
    monkeypatch.setattr(tk_app, "filedialog", _FileDialog)
    monkeypatch.setattr(tk_app, "messagebox", _MessageBox)
    monkeypatch.setattr(tk_app.backup, "verify_backup", lambda _path: {"contents": ["database.dump"]})
    monkeypatch.setattr(
        tk_app.backup,
        "write_restore_request",
        lambda _config_file, backup_dir: written.append(Path(backup_dir)),
    )

    app._restore_backup()

    assert written == []
    assert app.root.destroyed is False
    assert app.conn is not None


def test_restore_backup_reports_invalid_backup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _fake_app()
    _FileDialog.selected = str(tmp_path)
    _MessageBox.errors = []
    monkeypatch.setattr(tk_app, "filedialog", _FileDialog)
    monkeypatch.setattr(tk_app, "messagebox", _MessageBox)

    def fail(_path: Path) -> None:
        raise RuntimeError("缺少 database.dump")

    monkeypatch.setattr(tk_app.backup, "verify_backup", fail)

    app._restore_backup()

    assert _MessageBox.errors == ["缺少 database.dump"]
    assert app.root.destroyed is False


def test_pending_restore_is_applied_before_connect(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _fake_app()
    source = tmp_path / "backup"
    calls: list[tuple[str, Any]] = []
    monkeypatch.setattr(tk_app, "messagebox", _MessageBox)
    monkeypatch.setattr(tk_app.config_module, "config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(tk_app.backup, "read_restore_request", lambda _path: source)
    monkeypatch.setattr(tk_app.backup, "verify_backup", lambda path: calls.append(("verify", path)))
    monkeypatch.setattr(tk_app.backup, "create_backup", lambda path: calls.append(("safety", path)))
    monkeypatch.setattr(tk_app.backup, "restore_backup", lambda path: calls.append(("restore", path)))
    monkeypatch.setattr(tk_app.backup, "clear_restore_request", lambda _path: calls.append(("clear", None)))

    app._apply_pending_restore()

    assert calls[0] == ("verify", source)
    assert calls[1][0] == "safety"
    assert calls[2] == ("restore", source)
    assert calls[3] == ("clear", None)
    assert app.restored_from == source


def test_pending_restore_clears_request_after_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _fake_app()
    source = tmp_path / "backup"
    cleared: list[Path] = []
    _MessageBox.errors = []
    monkeypatch.setattr(tk_app, "messagebox", _MessageBox)
    monkeypatch.setattr(tk_app.config_module, "config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(tk_app.backup, "read_restore_request", lambda _path: source)
    monkeypatch.setattr(tk_app.backup, "verify_backup", lambda _path: {})
    monkeypatch.setattr(tk_app.backup, "create_backup", lambda _path: None)

    def fail(_path: Path) -> None:
        raise RuntimeError("pg_restore 失败")

    monkeypatch.setattr(tk_app.backup, "restore_backup", fail)
    monkeypatch.setattr(tk_app.backup, "clear_restore_request", lambda path: cleared.append(Path(path)))

    with pytest.raises(SystemExit):
        app._apply_pending_restore()

    assert cleared == [tmp_path / "config.json"]
    assert "pg_restore 失败" in _MessageBox.errors[0]
