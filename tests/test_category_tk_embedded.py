"""Startup database selection without creating a Tk window."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from category_tk.app import TkApp


class _Config:
    def __init__(self, mode: str = "external", dsn: str = "") -> None:
        self.mode = mode
        self.dsn = dsn
        self.saved = 0

    def database_mode(self) -> str:
        return self.mode

    def database_dsn(self) -> str:
        return self.dsn

    def save(self) -> None:
        self.saved += 1


def _app(config: _Config) -> TkApp:
    app = object.__new__(TkApp)
    app.config = config
    app.root = None
    app.embedded = None
    app._start_embedded_database = lambda: True
    app._first_run_setup = lambda **kwargs: False
    return app


def test_prepare_database_honours_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CATEGORY_DSN", "postgresql://u:p@h/db")
    app = _app(_Config(mode="external"))
    assert TkApp._prepare_database(app) is True


def test_prepare_database_starts_an_embedded_cluster() -> None:
    app = _app(_Config(mode="embedded"))
    assert TkApp._prepare_database(app) is True


def test_embedded_start_failure_falls_back_to_the_wizard_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CATEGORY_DSN", raising=False)
    app = _app(_Config(mode="embedded"))
    app._start_embedded_database = lambda: False
    calls: list[dict] = []
    app._first_run_setup = lambda **kwargs: calls.append(kwargs) or False
    assert TkApp._prepare_database(app) is False
    assert calls == [{"force_external": True}]


def test_prepare_database_uses_an_external_dsn_without_a_wizard() -> None:
    app = _app(_Config(mode="external", dsn="postgresql://u:p@h/db"))
    assert TkApp._prepare_database(app) is True


def test_prepare_database_runs_the_first_run_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CATEGORY_DSN", raising=False)
    app = _app(_Config(mode="external", dsn=""))
    called: list[str] = []
    app._first_run_setup = lambda **kwargs: called.append("setup") or False
    assert TkApp._prepare_database(app) is False
    assert called == ["setup"]
