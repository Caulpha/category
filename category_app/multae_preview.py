"""WebKit preview lifecycle for one ``.multae`` document.

The view still decides what HTML means (media tokens, file references), but
this controller owns the browser swap, debounce timer, stale flag and heading
scroll bridge.  Keeping that lifecycle here makes it possible to reason about
preview transitions without reading the editor/pool code.
"""

from __future__ import annotations

import json
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("WebKit", "6.0")
from gi.repository import GLib, Gtk, WebKit  # noqa: E402

from .markdown_render import has_math, preview_font_px  # noqa: E402
from .webview_lifecycle import dispose_webview  # noqa: E402
from . import diagnostics


class MultaePreview:
    """Own the preview WebViews, their debounce timer, and scroll jumps."""

    def __init__(
        self,
        container: Gtk.Overlay,
        *,
        make_webview: Callable[[], WebKit.WebView],
        current_text: Callable[[], str] | None,
        render_page: Callable[[str], str],
        render_body: Callable[[str], str],
        font_size: Callable[[], int],
        auto_preview: Callable[[], bool],
        on_state_changed: Callable[[], None],
        on_ready: Callable[[], None],
    ) -> None:
        self.container = container
        self._make_webview = make_webview
        self._current_text = current_text
        self._render_page = render_page
        self._render_body = render_body
        self._font_size = font_size
        self._auto_preview = auto_preview
        self._on_state_changed = on_state_changed
        self._on_ready = on_ready
        self.webview: WebKit.WebView | None = None
        self.pending: WebKit.WebView | None = None
        self.ready = False
        self.has_math = False
        self.generation = 0
        self.stale = False
        self.timer: int | None = None
        self.text = ""

    def attach(self) -> None:
        view = self._make_webview()
        self.webview = view
        view.connect("load-changed", self._on_initial_loaded)
        self.container.add_overlay(view)

    def set_text(self, text: str) -> None:
        self.text = text
        self.stale = False

    def schedule(self) -> None:
        if self.webview is None:
            return
        self.stale = True
        if not self._auto_preview():
            self._on_state_changed()
            return
        self._cancel_timer()
        self.timer = GLib.timeout_add(120, self._flush)

    def refresh(self) -> None:
        self._cancel_timer()
        self.stale = False
        self._flush()

    def load(self, text: str) -> None:
        """Load the first page into the already-attached WebView."""

        self.set_text(text)
        target = self.pending or self.webview
        if target is None:
            return
        self.has_math = has_math(text)
        target.load_html(self._render_page(text), None)

    def cancel(self) -> None:
        self._cancel_timer()

    def set_stale(self, stale: bool) -> None:
        self.stale = bool(stale)
        self._on_state_changed()

    def _cancel_timer(self) -> None:
        if self.timer is not None:
            GLib.source_remove(self.timer)
            self.timer = None

    def _discard_view(self, view: WebKit.WebView | None) -> None:
        if view is None:
            return
        attached = True
        get_parent = getattr(view, "get_parent", None)
        if callable(get_parent):
            try:
                attached = get_parent() is self.container
            except Exception as exc:
                diagnostics.report_exception(
                    "MultaePreview.discard_view.parent", exc, level="debug"
                )
                attached = False
        if attached:
            try:
                self.container.remove_overlay(view)
            except Exception as exc:
                diagnostics.report_exception(
                    "MultaePreview.discard_view.remove_overlay", exc, level="debug"
                )
        dispose_webview(view)

    def _flush(self) -> bool:
        self.timer = None
        self.stale = False
        self._on_state_changed()
        if self._current_text is None:
            return False
        text = self._current_text()
        self.text = text
        if self.webview is not None and self.ready:
            body = self._render_body(text)
            if "data-tex=" in body and not self.has_math:
                # The page was built without KaTeX; reload when math appears.
                self.ready = False
            else:
                script = "window.__multaeSetBody(" + json.dumps(body) + ");"
                try:
                    self.webview.evaluate_javascript(
                        script, -1, None, None, None, None, None
                    )
                except Exception:
                    self.ready = False
                else:
                    return False
        if self.pending is not None:
            old_pending = self.pending
            self.pending = None
            self._discard_view(old_pending)
        replacement = self._make_webview()
        replacement.set_opacity(0.0)
        replacement.set_can_target(False)
        self.generation += 1
        generation = self.generation
        self.pending = replacement
        self.container.add_overlay(replacement)
        replacement.connect("load-changed", self._on_load_changed, generation)
        GLib.idle_add(self._load_html)
        return False

    def _on_load_changed(self, webview: WebKit.WebView, event, generation: int) -> None:
        if generation != self.generation or webview is not self.pending:
            return
        if event != WebKit.LoadEvent.FINISHED:
            return
        old = self.webview
        self.webview = webview
        self.pending = None
        webview.set_opacity(1.0)
        webview.set_can_target(True)
        self.ready = True
        if old is not None and old is not webview:
            self._discard_view(old)
        self._on_ready()

    def _on_initial_loaded(self, _webview: WebKit.WebView, event) -> None:
        if event == WebKit.LoadEvent.FINISHED:
            self.ready = True
            self._on_ready()

    def _load_html(self) -> bool:
        target = self.pending or self.webview
        if target is None:
            return False
        self.has_math = has_math(self.text)
        target.load_html(self._render_page(self.text), None)
        return False

    def apply_font_size(self, font_size: int | None = None) -> None:
        size = self._font_size() if font_size is None else font_size
        px = preview_font_px(size)
        script = f"window.__categorySetFontSize && window.__categorySetFontSize({px:g});"
        for webview in (self.webview, self.pending):
            if webview is None:
                continue
            try:
                webview.evaluate_javascript(
                    script, -1, None, None, None, None, None
                )
            except Exception as exc:
                diagnostics.report_exception("MultaePreview.apply_font_size", exc, level="debug")

    def reload_page(self) -> None:
        """Re-render the current page with the same text (e.g. after theme change)."""
        target = self.pending or self.webview
        if target is None:
            return
        self._cancel_timer()
        self.ready = False
        if self.pending is not None:
            old_pending = self.pending
            self.pending = None
            self._discard_view(old_pending)
        replacement = self._make_webview()
        replacement.set_opacity(0.0)
        replacement.set_can_target(False)
        self.generation += 1
        generation = self.generation
        self.pending = replacement
        self.container.add_overlay(replacement)
        replacement.connect("load-changed", self._on_load_changed, generation)
        GLib.idle_add(self._load_html)

    def jump_to_heading(self, index: int, title: str) -> bool:
        if not self.ready or self.webview is None:
            return False
        script = f"""(() => {{
  const targetIndex = {int(index)};
  const targetTitle = {json.dumps(title)};
  const headings = Array.from(document.querySelectorAll('h1,h2,h3,h4,h5,h6'));
  const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
  let el = headings[targetIndex];
  if (!el || norm(el.textContent) !== norm(targetTitle)) {{
    const matches = headings.filter((h) => norm(h.textContent) === norm(targetTitle));
    if (matches.length) el = matches[0];
  }}
  if (el) {{
    el.scrollIntoView({{block: 'start', behavior: 'smooth'}});
    const old = el.style.outline;
    el.style.outline = '2px solid #3584e4';
    setTimeout(() => {{ el.style.outline = old; }}, 1200);
  }}
}})();"""
        try:
            self.webview.evaluate_javascript(
                script, -1, None, None, None, None, None
            )
        except Exception:
            return False
        return True

    def destroy(self) -> None:
        self._cancel_timer()
        self.generation += 1
        views = (self.webview, self.pending)
        self.webview = None
        self.pending = None
        self.ready = False
        seen: set[int] = set()
        for view in views:
            if view is None or id(view) in seen:
                continue
            seen.add(id(view))
            self._discard_view(view)
