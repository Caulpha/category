"""GTK page that embeds per's complete web interface."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("WebKit", "6.0")
from gi.repository import Gio, Gtk, WebKit  # noqa: E402

from .runtime import ensure_server  # noqa: E402


def _external(uri: str) -> None:
    try:
        Gio.AppInfo.launch_default_for_uri(uri, None)
    except Exception:
        pass


def _error_page(message: str) -> Gtk.Widget:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    box.set_halign(Gtk.Align.CENTER)
    box.set_valign(Gtk.Align.CENTER)
    box.set_hexpand(True)
    box.set_vexpand(True)
    title = Gtk.Label(label="per 无法启动")
    title.add_css_class("title-2")
    detail = Gtk.Label(label=message)
    detail.set_wrap(True)
    detail.set_selectable(True)
    box.append(title)
    box.append(detail)
    return box


def _is_local(uri: str, base: str) -> bool:
    return uri == base or uri.startswith(base + "/") or uri.startswith(base + "?")


def build_page(_page_context):
    try:
        server = ensure_server()
    except Exception as exc:
        return _error_page(f"无法启动内置 per 服务：{exc}")

    view = WebKit.WebView()
    view.set_hexpand(True)
    view.set_vexpand(True)
    base = server.url.rstrip("/")

    def on_decide_policy(_view, decision, decision_type):
        if decision_type != WebKit.PolicyDecisionType.NAVIGATION_ACTION:
            return False
        action = decision.get_navigation_action()
        uri = action.get_request().get_uri() if action else ""
        if not uri or uri.startswith("about:") or _is_local(uri, base):
            return False
        decision.ignore()
        _external(uri)
        return True

    def on_create(_view, navigation_action):
        request = navigation_action.get_request()
        uri = request.get_uri() if request else ""
        if uri and not _is_local(uri, base):
            _external(uri)
        return None

    view.connect("decide-policy", on_decide_policy)
    view.connect("create", on_create)
    view.load_uri(base)
    return view


__all__ = ["build_page"]
