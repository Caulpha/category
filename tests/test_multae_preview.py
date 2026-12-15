from __future__ import annotations

import gi

gi.require_version("WebKit", "6.0")
from gi.repository import WebKit

from category_app.multae_preview import MultaePreview


class FakeContainer:
    def __init__(self) -> None:
        self.overlays: list[FakeWebView] = []

    def add_overlay(self, widget) -> None:
        self.overlays.append(widget)

    def remove_overlay(self, widget) -> None:
        self.overlays.remove(widget)


class FakeWebView:
    def __init__(self) -> None:
        self.handlers: list[tuple[str, object]] = []
        self.html = ""
        self.scripts: list[str] = []
        self.opacity = 1.0
        self.can_target = True

    def connect(self, name: str, callback, *args) -> None:
        self.handlers.append((name, (callback, args)))

    def load_html(self, html: str, base_uri) -> None:
        self.html = html

    def evaluate_javascript(self, *args) -> None:
        self.scripts.append(args[0])

    def set_opacity(self, opacity: float) -> None:
        self.opacity = opacity

    def set_can_target(self, value: bool) -> None:
        self.can_target = value

    def emit_load_finished(self) -> None:
        for _name, (callback, args) in self.handlers:
            callback(self, WebKit.LoadEvent.FINISHED, *args)


def make_preview(**overrides):
    container = FakeContainer()
    views: list[FakeWebView] = []

    def make_view() -> FakeWebView:
        view = FakeWebView()
        views.append(view)
        return view

    options = dict(
        make_webview=make_view,
        current_text=lambda: "body",
        render_page=lambda text: f"<html>{text}</html>",
        render_body=lambda text: f"<body>{text}</body>",
        font_size=lambda: 13,
        auto_preview=lambda: True,
        on_state_changed=lambda: None,
        on_ready=lambda: None,
    )
    options.update(overrides)
    controller = MultaePreview(container, **options)
    return controller, container, views


def test_attach_loads_page_and_tracks_text():
    controller, container, views = make_preview()
    controller.attach()
    assert container.overlays == views

    controller.load("# Title")
    assert controller.text == "# Title"
    assert not controller.stale
    assert views[0].html == "<html># Title</html>"


def test_flush_updates_body_without_reloading():
    controller, _container, views = make_preview()
    controller.attach()
    controller.ready = True
    controller.set_text("old")

    controller.refresh()

    assert controller.text == "body"
    assert views[0].scripts
    assert "window.__multaeSetBody(" in views[0].scripts[0]
    assert controller.pending is None


def test_math_appearance_falls_back_to_a_full_reload():
    controller, container, views = make_preview()
    controller.attach()
    controller.ready = True
    controller.set_text("old")
    controller._render_body = lambda text: '<span data-tex="x"></span>'

    controller.refresh()

    assert controller.pending is not None
    assert controller.pending in container.overlays
    assert not controller.ready
    controller.pending.emit_load_finished()
    assert controller.webview is views[-1]
    assert controller.pending is None
    assert controller.ready


def test_stale_flag_when_manual_preview_is_off():
    controller, _container, _views = make_preview(auto_preview=lambda: False)
    controller.attach()
    controller.schedule()
    assert controller.stale
    assert controller.timer is None


def test_heading_jump_requires_ready():
    controller, _container, views = make_preview()
    controller.attach()
    assert not controller.jump_to_heading(0, "Title")
    controller.ready = True
    assert controller.jump_to_heading(0, "Title")
    assert "scrollIntoView" in views[0].scripts[-1]


def test_replacement_disposes_the_previous_webview():
    controller, container, views = make_preview()
    controller.attach()
    controller.ready = True
    controller.set_text("old")
    controller._render_body = lambda text: '<span data-tex="x"></span>'

    old = controller.webview
    controller.refresh()
    pending = controller.pending
    assert pending is not None
    pending.emit_load_finished()

    assert controller.webview is pending
    assert old in views
    assert getattr(old, "_category_webview_disposed", False)
    assert old not in container.overlays
    assert container.overlays == [pending]


def test_destroy_disposes_current_and_pending_webviews():
    controller, container, _views = make_preview()
    controller.attach()
    controller.ready = True
    controller.set_text("old")
    controller._render_body = lambda text: '<span data-tex="x"></span>'
    controller.refresh()

    current = controller.webview
    pending = controller.pending
    assert current is not None
    assert pending is not None
    controller.destroy()

    assert controller.webview is None
    assert controller.pending is None
    assert container.overlays == []
    assert getattr(current, "_category_webview_disposed", False)
    assert getattr(pending, "_category_webview_disposed", False)
