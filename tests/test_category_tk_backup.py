"""UI-flow tests for creating backups from the Tk frontend."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from category_app.backup import BackupResult
from category_tk import app as tk_app


class _Root:
    def update_idletasks(self) -> None:
        pass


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


def _fake_app() -> Any:
    app = object.__new__(tk_app.TkApp)
    app.root = _Root()
    app.status = ""
    app.error = False
    app._set_status = lambda message, error=False: (
        setattr(app, "status", message),
        setattr(app, "error", error),
    )
    return app


def test_backup_now_creates_backup_and_reports_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _fake_app()
    destination = tmp_path / "backups"
    destination.mkdir()
    _FileDialog.selected = str(destination)
    _MessageBox.errors = []
    _MessageBox.infos = []
    calls: list[Path] = []
    result = BackupResult(
        path=destination / "category-backup-20261205-000000",
        dump_bytes=2048,
        file_count=3,
        history_count=2,
        vector_count=1,
        total_bytes=4096,
    )
    monkeypatch.setattr(tk_app, "filedialog", _FileDialog)
    monkeypatch.setattr(tk_app, "messagebox", _MessageBox)
    monkeypatch.setattr(tk_app.backup, "create_backup", lambda path: calls.append(path) or result)

    app._backup_now()

    assert calls == [destination]
    assert app.status == f"备份已完成：{result.path}"
    assert "数据库 dump：2,048 字节" in _MessageBox.infos[0]
    assert "文件：3 个" in _MessageBox.infos[0]
    assert _MessageBox.errors == []


def test_backup_now_can_be_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _fake_app()
    _FileDialog.selected = None
    calls: list[Path] = []
    monkeypatch.setattr(tk_app, "filedialog", _FileDialog)
    monkeypatch.setattr(tk_app.backup, "create_backup", lambda path: calls.append(path))

    app._backup_now()

    assert calls == []
    assert app.status == ""


def test_backup_now_reports_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = _fake_app()
    _FileDialog.selected = str(tmp_path)
    _MessageBox.errors = []
    _MessageBox.infos = []
    monkeypatch.setattr(tk_app, "filedialog", _FileDialog)
    monkeypatch.setattr(tk_app, "messagebox", _MessageBox)

    def fail(_path: Path) -> None:
        raise RuntimeError("pg_dump 未找到")

    monkeypatch.setattr(tk_app.backup, "create_backup", fail)

    app._backup_now()

    assert "备份失败" in app.status
    assert app.error is True
    assert _MessageBox.errors == ["pg_dump 未找到"]
    assert _MessageBox.infos == []


def test_open_backup_dir_reports_missing_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _fake_app()
    _MessageBox.infos = []
    monkeypatch.setattr(tk_app, "messagebox", _MessageBox)
    monkeypatch.setattr(tk_app.Path, "home", classmethod(lambda cls: tmp_path))

    app._open_backup_dir()

    assert "还没有备份目录" in _MessageBox.infos[0]
