"""Default desktop WebKit shell for the shared Category web UI.

The default ``category`` command (alias ``category-web``) starts the local
reader/editor HTTP service in-process and shows the same pages and API in a
WebKit 6 window.  The legacy GTK editor remains available as ``category-gtk``.
A local owner is signed in automatically through a session cookie kept in an
ephemeral WebKit network session; there is no owner login bypass in the web
server itself.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

_TYPELIB_DIR = Path(__file__).resolve().parent / "vendor" / "girepository-1.0"
if _TYPELIB_DIR.is_dir():
    _old_typelib_path = os.environ.get("GI_TYPELIB_PATH")
    os.environ["GI_TYPELIB_PATH"] = str(_TYPELIB_DIR) + (
        os.pathsep + _old_typelib_path if _old_typelib_path else ""
    )

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Soup", "3.0")
gi.require_version("WebKit", "6.0")
from gi.repository import Gio, GLib, Gtk, Pango, Soup, WebKit  # noqa: E402

from . import __version__, accounts, db, diagnostics, operations, service, web_reader  # noqa: E402
from .migrate import apply_migrations  # noqa: E402
from .webview_lifecycle import cleanup_widget_tree  # noqa: E402

GLib.set_prgname("category-web")

APP_ID = os.environ.get("CATEGORY_WEB_APP_ID", "local.category.web")
HOST = "127.0.0.1"
WINDOW_TITLE = "Category"


def _absolute_url(uri: str, base_url: str) -> str:
    if not uri:
        return ""
    try:
        if urlsplit(uri).scheme:
            return uri
    except ValueError:
        return uri
    return urljoin(base_url, uri)


def _origin(uri: str) -> tuple[str, str, int] | None:
    try:
        parts = urlsplit(uri)
        if parts.scheme not in {"http", "https"}:
            return None
        host = parts.hostname
        if not host:
            return None
        port = parts.port
    except ValueError:
        return None
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    return parts.scheme, host.lower(), port


def classify_url(uri: str, base_url: str) -> str:
    """Classify a navigation URI relative to the local web service."""

    absolute = _absolute_url(uri, base_url)
    try:
        scheme = urlsplit(absolute).scheme.lower()
    except ValueError:
        return "other"
    if scheme in {"http", "https"}:
        origin = _origin(absolute)
        if origin is not None and origin == _origin(base_url):
            return "local"
        return "external"
    if scheme in {"mailto", "tel"}:
        return "external"
    if scheme == "about":
        return "about"
    return "other"


def policy_action(
    uri: str,
    base_url: str,
    *,
    new_window: bool = False,
    user_gesture: bool = False,
) -> str:
    """Return what the shell should do with a navigation decision.

    ``allow`` lets WebKit perform the current-view navigation, ``load`` loads
    a target-blank local URL in the same view, ``open_external`` hands the URI
    to the desktop's default application after ignoring it in WebKit and
    ``ignore`` simply cancels it.
    """

    kind = classify_url(uri, base_url)
    if kind == "local":
        return "load" if new_window else "allow"
    if kind == "external":
        return "open_external" if new_window or user_gesture else "ignore"
    if kind == "about":
        return "ignore" if new_window else "allow"
    return "ignore"


def safe_download_name(suggested: str) -> str:
    """Strip directory components and control characters from a filename."""

    raw = str(suggested or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(
        char for char in raw if char.isprintable() and char not in {"/", "\\"}
    ).strip()
    if name in {"", ".", ".."}:
        return "download"
    return name


def default_download_dir() -> Path:
    """Return the user's download directory, falling back to ~/Downloads."""

    location = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
    if location:
        return Path(location)
    try:
        return Path.home() / "Downloads"
    except RuntimeError:
        return Path.cwd()


def unique_download_path(directory: str | Path, suggested: str) -> Path:
    """Pick a non-existing destination, preserving the suggested extension."""

    folder = Path(directory)
    name = safe_download_name(suggested)
    candidate = folder / name
    if not candidate.exists():
        return candidate
    suffix = Path(name).suffix
    stem = name[: -len(suffix)] if suffix else name
    counter = 1
    while True:
        candidate = folder / f"{stem} ({counter}){suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def build_session_cookie(base_url: str, token: str) -> Soup.Cookie:
    """Build the HttpOnly web-session cookie for the local desktop view."""

    host = urlsplit(base_url).hostname
    if not host:
        raise ValueError("本地服务地址缺少主机名")
    cookie = Soup.Cookie.new(accounts.SESSION_COOKIE, token, host, "/", -1)
    cookie.set_http_only(True)
    cookie.set_same_site_policy(Soup.SameSitePolicy.LAX)
    return cookie


class LocalReaderServer:
    """Own the in-process HTTP server and its daemon thread."""

    def __init__(
        self,
        *,
        host: str = HOST,
        port: int = 0,
        reader: web_reader.WebReader | None = None,
        static_root: str | Path | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.reader = reader
        self.static_root = static_root
        self.base_url = ""
        self._server: web_reader.ReaderHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> str:
        if self._server is not None:
            return self.base_url
        server = web_reader.create_server(
            self.host,
            self.port,
            reader=self.reader,
            static_root=self.static_root,
        )
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
            name="category-web-shell-http",
        )
        self._server = server
        self._thread = thread
        thread.start()
        host, port = server.server_address[:2]
        self.base_url = f"http://{host}:{port}/"
        return self.base_url

    def stop(self) -> None:
        server, thread = self._server, self._thread
        self._server = None
        self._thread = None
        self.base_url = ""
        if server is None:
            return
        try:
            server.shutdown()
        finally:
            server.server_close()
            if thread is not None:
                thread.join(timeout=5.0)


class DesktopBackend:
    """Prepare the database and web service, plus the automatic owner session."""

    def __init__(
        self,
        *,
        server: Any | None = None,
        connect: Any | None = None,
        migrate: Any | None = None,
        open_session: Any | None = None,
        close_session: Any | None = None,
        ensure_dirs: Any | None = None,
    ) -> None:
        self._server = server if server is not None else LocalReaderServer()
        self._connect = connect or db.connect
        self._migrate = migrate or apply_migrations
        self._open_session = open_session or operations.create_owner_session
        self._close_session = close_session or operations.logout_account
        self._ensure_dirs = ensure_dirs or service.ensure_managed_dirs
        self._token: str | None = None
        self._started = False

    def start(self) -> tuple[str, str | None]:
        if self._started:
            raise RuntimeError("桌面服务已经启动")
        self._ensure_dirs()
        with self._connect() as conn:
            self._migrate(conn)
        try:
            base_url = self._server.start()
        except Exception:
            self._server.stop()
            raise
        self._started = True
        try:
            opened = self._open_session()
        except Exception:
            self.stop()
            raise
        token = opened[0] if opened is not None else None
        self._token = token
        return base_url, token

    def stop(self) -> None:
        if not self._started:
            return
        self._started = False
        token, self._token = self._token, None
        try:
            if token:
                self._close_session(token)
        finally:
            self._server.stop()


class ShellWindow(Gtk.ApplicationWindow):
    """The native window around the shared web UI."""

    def __init__(
        self,
        application: "ShellApplication",
        base_url: str,
        *,
        session_token: str | None = None,
    ) -> None:
        super().__init__(application=application)
        self._base_url = base_url
        self._session_token = session_token
        self._started = False
        self._closed = False
        self._close_approved = False
        self._download_dir = default_download_dir()
        self._failed_downloads: set[int] = set()

        self._network_session = WebKit.NetworkSession.new_ephemeral()
        self._view = WebKit.WebView(network_session=self._network_session)
        self._view.set_hexpand(True)
        self._view.set_vexpand(True)
        self._view.connect("decide-policy", self._on_decide_policy)
        self._view.connect("close", self._on_view_closed)
        self._view.connect("load-changed", self._on_load_changed)
        self._view.connect("load-failed", self._on_load_failed)
        self._view.connect("notify::title", self._on_title_changed)
        self._view.connect("notify::uri", self._on_uri_changed)
        self._network_session.connect("download-started", self._on_download_started)

        self._build_header()

        self.set_title(WINDOW_TITLE)
        self.set_default_size(1220, 860)
        self.set_child(self._view)
        self.connect("close-request", self._on_close_request)

        self._sync_navigation()
        self._notice.set_text("")

    def _build_header(self) -> None:
        header = Gtk.HeaderBar()
        self.set_titlebar(header)

        navigation = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        navigation.add_css_class("linked")
        self._back_button = self._navigation_button(
            "go-previous-symbolic", "后退", self._on_back
        )
        self._forward_button = self._navigation_button(
            "go-next-symbolic", "前进", self._on_forward
        )
        self._reload_button = self._navigation_button(
            "view-refresh-symbolic", "刷新", self._on_reload
        )
        self._home_button = self._navigation_button(
            "go-home-symbolic", "首页", self._on_home
        )
        for button in (
            self._home_button,
            self._back_button,
            self._forward_button,
            self._reload_button,
        ):
            navigation.append(button)
        header.pack_start(navigation)

        self._title_label = Gtk.Label(label=WINDOW_TITLE)
        self._title_label.add_css_class("title")
        self._title_label.set_ellipsize(Pango.EllipsizeMode.END)
        self._title_label.set_max_width_chars(56)
        header.set_title_widget(self._title_label)

        self._notice = Gtk.Label()
        self._notice.add_css_class("dim-label")
        self._notice.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self._notice.set_max_width_chars(30)
        header.pack_end(self._notice)

    @staticmethod
    def _navigation_button(
        icon_name: str,
        tooltip: str,
        callback: Any,
    ) -> Gtk.Button:
        button = Gtk.Button.new_from_icon_name(icon_name)
        button.add_css_class("flat")
        button.set_tooltip_text(tooltip)
        button.connect("clicked", callback)
        return button

    # -- startup and teardown -------------------------------------------

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        if self._session_token:
            try:
                cookie = build_session_cookie(self._base_url, self._session_token)
                manager = self._network_session.get_cookie_manager()
                manager.add_cookie(cookie, None, self._on_cookie_added, None)
                return
            except Exception as exc:
                diagnostics.report_exception(
                    "desktop_shell.inject_session_cookie", exc, level="warning"
                )
        self._view.load_uri(self._base_url)

    def _on_cookie_added(self, manager: Any, result: Any, _user_data: Any) -> None:
        try:
            manager.add_cookie_finish(result)
        except Exception as exc:
            diagnostics.report_exception(
                "desktop_shell.finish_session_cookie", exc, level="warning"
            )
        if not self._closed:
            self._view.load_uri(self._base_url)

    def _on_close_request(self, *_args: Any) -> bool:
        if self._close_approved or self._closed:
            self._closed = True
            cleanup_widget_tree(self._view)
            return False
        # WebKit runs the shared frontend's beforeunload handler here. Keep the
        # native window alive until the page confirms that closing is allowed.
        self._view.try_close()
        return True

    def _on_view_closed(self, *_args: Any) -> None:
        self._close_approved = True
        self.close()

    # -- navigation chrome ----------------------------------------------

    def _on_back(self, *_args: Any) -> None:
        if self._view.can_go_back():
            self._view.go_back()

    def _on_forward(self, *_args: Any) -> None:
        if self._view.can_go_forward():
            self._view.go_forward()

    def _on_reload(self, *_args: Any) -> None:
        self._view.reload()

    def _on_home(self, *_args: Any) -> None:
        self._view.load_uri(self._base_url)

    def _sync_navigation(self) -> None:
        self._back_button.set_sensitive(self._view.can_go_back())
        self._forward_button.set_sensitive(self._view.can_go_forward())

    def _set_notice(self, text: str, tooltip: str | None = None) -> None:
        self._notice.set_text(text)
        self._notice.set_tooltip_text(tooltip)

    # -- web view events -------------------------------------------------

    def _on_load_changed(self, _view: Any, event: Any) -> None:
        if event == WebKit.LoadEvent.STARTED:
            self._set_notice("")
        self._sync_navigation()

    def _on_uri_changed(self, *_args: Any) -> None:
        self._sync_navigation()

    def _on_title_changed(self, *_args: Any) -> None:
        title = (self._view.get_title() or "").strip() or WINDOW_TITLE
        self.set_title(title)
        self._title_label.set_text(title)

    def _on_load_failed(
        self,
        _view: Any,
        _event: Any,
        failing_uri: str,
        error: Any,
    ) -> None:
        message = getattr(error, "message", str(error))
        diagnostics.logger.warning(
            "category-web load failed: %s: %s", failing_uri, message
        )
        self._set_notice("页面加载失败", f"{failing_uri}: {message}")

    def _on_decide_policy(
        self,
        _view: Any,
        decision: Any,
        decision_type: Any,
    ) -> bool:
        if decision_type not in {
            WebKit.PolicyDecisionType.NAVIGATION_ACTION,
            WebKit.PolicyDecisionType.NEW_WINDOW_ACTION,
        }:
            return False
        action = decision.get_navigation_action()
        if action is None:
            return False
        request = action.get_request()
        uri = request.get_uri() if request is not None else ""
        new_window = decision_type == WebKit.PolicyDecisionType.NEW_WINDOW_ACTION
        try:
            user_gesture = bool(action.is_user_gesture())
        except Exception:
            user_gesture = False
        choice = policy_action(
            uri,
            self._base_url,
            new_window=new_window,
            user_gesture=user_gesture,
        )
        if choice == "allow":
            return False
        decision.ignore()
        if choice == "load":
            GLib.idle_add(self._load_uri_idle, uri)
        elif choice == "open_external":
            self._open_external(uri)
        return True

    def _load_uri_idle(self, uri: str) -> bool:
        if not self._closed:
            self._view.load_uri(uri)
        return False

    def _open_external(self, uri: str) -> None:
        try:
            Gio.AppInfo.launch_default_for_uri(uri, None)
        except Exception as exc:
            diagnostics.report_exception(
                "desktop_shell.open_external", exc, level="warning"
            )
            self._set_notice("无法打开链接", uri)

    # -- downloads -------------------------------------------------------

    def _on_download_started(self, _session: Any, download: Any) -> None:
        download.set_allow_overwrite(False)
        download.connect("decide-destination", self._on_download_destination)
        download.connect("failed", self._on_download_failed)
        download.connect("finished", self._on_download_finished)
        self._set_notice("正在下载…")

    def _on_download_destination(self, download: Any, suggested: str) -> bool:
        try:
            self._download_dir.mkdir(parents=True, exist_ok=True)
            target = unique_download_path(self._download_dir, suggested)
            download.set_destination(str(target))
        except Exception as exc:
            diagnostics.report_exception(
                "desktop_shell.download_destination", exc, level="warning"
            )
            return False
        return True

    def _on_download_failed(self, download: Any, error: Any) -> None:
        self._failed_downloads.add(id(download))
        message = getattr(error, "message", str(error))
        self._set_notice("下载失败", message)

    def _on_download_finished(self, download: Any) -> None:
        failed = id(download)
        if failed in self._failed_downloads:
            self._failed_downloads.discard(failed)
            return
        destination = download.get_destination()
        if destination:
            self._set_notice(f"已下载：{Path(destination).name}", destination)
        else:
            self._set_notice("下载完成")


class ShellApplication(Gtk.Application):
    """GTK application that opens the shared web UI in a WebKit window."""

    def __init__(self) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
        )
        self._window: ShellWindow | None = None
        self._error_window: Gtk.ApplicationWindow | None = None
        self._backend: DesktopBackend | None = None
        self.connect("shutdown", self._on_shutdown)

    def do_activate(self) -> None:
        if self._window is not None:
            self._window.present()
            return
        if self._error_window is not None:
            self._error_window.present()
            return
        backend = DesktopBackend()
        window: ShellWindow | None = None
        try:
            base_url, token = backend.start()
            window = ShellWindow(self, base_url, session_token=token)
            window.present()
            window.start()
        except Exception as exc:
            diagnostics.report_exception(
                "desktop_shell.activate", exc, level="error"
            )
            if window is not None:
                window.close()
            backend.stop()
            self._show_startup_error(str(exc))
            return
        self._backend = backend
        self._window = window

    def _show_startup_error(self, message: str) -> None:
        if self._error_window is not None:
            self._error_window.present()
            return
        window = Gtk.ApplicationWindow(
            application=self, title="category-web 无法启动"
        )
        window.set_default_size(560, 220)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        box.set_margin_start(18)
        box.set_margin_end(18)
        label = Gtk.Label(label=message, xalign=0, selectable=True, wrap=True)
        box.append(label)
        hint = Gtk.Label(
            label="请检查数据库连接与迁移状态后重试。",
            xalign=0,
            wrap=True,
        )
        hint.add_css_class("dim-label")
        box.append(hint)
        button = Gtk.Button(label="退出")
        button.set_halign(Gtk.Align.END)
        button.connect("clicked", lambda *_args: self.quit())
        box.append(button)
        window.set_child(box)
        self._error_window = window
        window.present()

    def _on_shutdown(self, *_args: Any) -> None:
        backend, self._backend = self._backend, None
        if backend is None:
            return
        try:
            backend.stop()
        except Exception as exc:
            diagnostics.report_exception(
                "desktop_shell.shutdown", exc, level="warning"
            )


def _program_name() -> str:
    invoked = Path(sys.argv[0]).name
    if invoked in {"category", "category-web"}:
        return invoked
    return "category"


def main(argv: list[str] | None = None) -> int:
    prog = _program_name()
    parser = argparse.ArgumentParser(
        prog=prog,
        description="在桌面窗口中打开共享的 Category Web 界面。",
    )
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="检查 GTK、数据库、迁移和备份工具",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"{prog} {__version__}",
    )
    parsed = parser.parse_args(argv)
    if parsed.doctor:
        from .doctor import main as doctor_main

        return doctor_main()
    diagnostics.configure_logging()
    diagnostics.logger.info("%s starting", prog)
    app = ShellApplication()
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main())
