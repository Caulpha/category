"""Tests for the desktop WebKit shell around the shared web frontend."""

from __future__ import annotations

import urllib.request

import pytest

from category_app import desktop_shell, web_reader

BASE = "http://127.0.0.1:8765/"


def test_classify_url_keeps_the_local_origin_separate_from_external_links():
    assert desktop_shell.classify_url("http://127.0.0.1:8765/files", BASE) == "local"
    assert desktop_shell.classify_url("/api/files/1", BASE) == "local"
    assert desktop_shell.classify_url("http://127.0.0.1:9000/", BASE) == "external"
    assert desktop_shell.classify_url("https://127.0.0.1:8765/", BASE) == "external"
    assert desktop_shell.classify_url("https://example.com/", BASE) == "external"
    assert desktop_shell.classify_url("mailto:owner@example.com", BASE) == "external"
    assert desktop_shell.classify_url("about:blank", BASE) == "about"
    assert desktop_shell.classify_url("javascript:alert(1)", BASE) == "other"
    assert desktop_shell.classify_url("file:///tmp/a.txt", BASE) == "other"


@pytest.mark.parametrize(
    ("uri", "new_window", "user_gesture", "expected"),
    [
        ("/file/1", False, False, "allow"),
        ("/file/1", True, False, "load"),
        ("https://example.com/", False, True, "open_external"),
        ("https://example.com/", False, False, "ignore"),
        ("https://example.com/", True, False, "open_external"),
        ("mailto:owner@example.com", True, False, "open_external"),
        ("about:blank", False, False, "allow"),
        ("about:blank", True, False, "ignore"),
        ("data:text/plain,hello", False, False, "ignore"),
        ("data:text/plain,hello", True, True, "ignore"),
    ],
)
def test_policy_action_choices(uri, new_window, user_gesture, expected):
    assert (
        desktop_shell.policy_action(
            uri,
            BASE,
            new_window=new_window,
            user_gesture=user_gesture,
        )
        == expected
    )


def test_policy_action_opens_external_same_window_links_only_for_user_gestures():
    assert desktop_shell.policy_action("https://example.com/", BASE) == "ignore"
    assert (
        desktop_shell.policy_action(
            "https://example.com/", BASE, user_gesture=True
        )
        == "open_external"
    )


def test_download_names_are_sanitized_and_de_duplicated(tmp_path):
    assert desktop_shell.safe_download_name("notes/report.pdf") == "report.pdf"
    assert desktop_shell.safe_download_name("C:\\temp\\report.pdf") == "report.pdf"
    assert desktop_shell.safe_download_name("../") == "download"
    assert desktop_shell.safe_download_name("bad\x00name.txt") == "badname.txt"

    first = desktop_shell.unique_download_path(tmp_path, "report.pdf")
    assert first == tmp_path / "report.pdf"
    first.write_text("one", encoding="utf-8")
    second = desktop_shell.unique_download_path(tmp_path, "report.pdf")
    assert second == tmp_path / "report (1).pdf"
    second.write_text("two", encoding="utf-8")
    assert desktop_shell.unique_download_path(tmp_path, "report.pdf") == (
        tmp_path / "report (2).pdf"
    )
    assert desktop_shell.unique_download_path(tmp_path, "README") == tmp_path / "README"
    (tmp_path / "README").write_text("x", encoding="utf-8")
    assert desktop_shell.unique_download_path(tmp_path, "README") == tmp_path / "README (1)"


def test_session_cookie_is_local_http_only_and_same_site_lax():
    cookie = desktop_shell.build_session_cookie(BASE, "token-value")

    assert cookie.get_name() == "category_session"
    assert cookie.get_value() == "token-value"
    assert cookie.get_domain() == "127.0.0.1"
    assert cookie.get_path() == "/"
    assert cookie.get_http_only() is True
    assert cookie.get_secure() is False
    assert cookie.get_same_site_policy() == desktop_shell.Soup.SameSitePolicy.LAX


def test_session_cookie_rejects_a_base_url_without_a_host():
    with pytest.raises(ValueError, match="本地服务地址缺少主机名"):
        desktop_shell.build_session_cookie("not-a-url", "token")


def _no_database():
    raise AssertionError("static asset must not touch the database")


def test_local_reader_server_serves_static_assets_and_stops():
    reader = web_reader.WebReader(connect=_no_database)
    server = desktop_shell.LocalReaderServer(port=0, reader=reader)
    base_url = server.start()
    try:
        assert base_url.startswith("http://127.0.0.1:")
        assert base_url.endswith("/")
        assert server.start() == base_url
        with urllib.request.urlopen(
            base_url + "manifest.webmanifest", timeout=5
        ) as response:
            assert response.status == 200
            assert "Category Reader" in response.read().decode("utf-8")
    finally:
        server.stop()
    assert server.base_url == ""
    server.stop()


class _FakeConnection:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def __enter__(self):
        self.events.append("connect")
        return self

    def __exit__(self, *_args):
        self.events.append("close")
        return False


class _FakeServer:
    def __init__(
        self,
        events: list[str],
        *,
        fail_start: bool = False,
    ) -> None:
        self.events = events
        self.fail_start = fail_start

    def start(self) -> str:
        self.events.append("server.start")
        if self.fail_start:
            raise RuntimeError("bind failed")
        return BASE

    def stop(self) -> None:
        self.events.append("server.stop")


def _backend(events, *, open_session=None, close_session=None, server=None):
    if open_session is None:
        open_session = lambda: events.append("open_session") or ("owner-token", object())
    if close_session is None:
        close_session = lambda token: events.append(f"close_session:{token}")
    return desktop_shell.DesktopBackend(
        server=server if server is not None else _FakeServer(events),
        connect=lambda: _FakeConnection(events),
        migrate=lambda _conn: events.append("migrate"),
        open_session=open_session,
        close_session=close_session,
        ensure_dirs=lambda: events.append("ensure_dirs"),
    )


def test_desktop_backend_migrates_starts_the_server_and_opens_the_owner_session():
    events: list[str] = []
    backend = _backend(events)

    assert backend.start() == (BASE, "owner-token")
    assert events == [
        "ensure_dirs",
        "connect",
        "migrate",
        "close",
        "server.start",
        "open_session",
    ]

    backend.stop()
    assert events[-2:] == ["close_session:owner-token", "server.stop"]
    backend.stop()
    assert events[-2:] == ["close_session:owner-token", "server.stop"]


def test_desktop_backend_allows_anonymous_startup_before_owner_setup():
    events: list[str] = []
    closed: list[str] = []
    backend = _backend(
        events,
        open_session=lambda: events.append("open_session") or None,
        close_session=closed.append,
    )

    assert backend.start() == (BASE, None)
    backend.stop()

    assert closed == []
    assert events[-1] == "server.stop"


def test_desktop_backend_stops_the_server_when_starting_it_fails():
    events: list[str] = []
    backend = _backend(events, server=_FakeServer(events, fail_start=True))

    with pytest.raises(RuntimeError, match="bind failed"):
        backend.start()

    assert "server.start" in events
    assert "server.stop" in events
    assert "open_session" not in events
    events.clear()
    backend.stop()
    assert events == []


def test_desktop_backend_stops_the_server_when_opening_a_session_fails():
    events: list[str] = []

    def fail_session():
        events.append("open_session")
        raise RuntimeError("session failed")

    backend = _backend(events, open_session=fail_session)

    with pytest.raises(RuntimeError, match="session failed"):
        backend.start()

    assert events[-2:] == ["open_session", "server.stop"]
    events.clear()
    backend.stop()
    assert events == []


def test_shell_window_close_waits_for_the_web_view_before_unload(monkeypatch):
    cleaned_up: list[object] = []

    class _FakeView:
        try_close_calls = 0

        def try_close(self) -> None:
            self.try_close_calls += 1

    class _FakeWindow:
        def __init__(self) -> None:
            self._closed = False
            self._close_approved = False
            self._view = _FakeView()
            self.close_calls = 0

        def close(self) -> None:
            self.close_calls += 1

    monkeypatch.setattr(
        desktop_shell, "cleanup_widget_tree", cleaned_up.append
    )
    window = _FakeWindow()

    assert desktop_shell.ShellWindow._on_close_request(window) is True
    assert window._view.try_close_calls == 1
    assert cleaned_up == []

    desktop_shell.ShellWindow._on_view_closed(window)
    assert window.close_calls == 1

    assert desktop_shell.ShellWindow._on_close_request(window) is False
    assert cleaned_up == [window._view]
    assert window._closed is True


def test_main_version_reports_the_invoked_command(monkeypatch, capsys):
    for name in ("category", "category-web"):
        monkeypatch.setattr(desktop_shell.sys, "argv", [f"/usr/bin/{name}", "--version"])
        with pytest.raises(SystemExit) as excinfo:
            desktop_shell.main(["--version"])
        assert excinfo.value.code == 0
        assert capsys.readouterr().out.strip() == f"{name} {desktop_shell.__version__}"


def test_main_doctor_delegates_without_starting_the_shell(monkeypatch):
    import category_app.doctor as doctor

    monkeypatch.setattr(doctor, "main", lambda: 7)
    assert desktop_shell.main(["--doctor"]) == 7
