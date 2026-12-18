"""Markdown tag-note editor with an inline preview.

The tag page used to expose a single-line ``Gtk.Entry``.  A note is prose and
often spans several lines, so this widget keeps the editing affordance small
while growing with the content and showing the rendered Markdown underneath.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

_TYPELIB_DIR = Path(__file__).resolve().parent / "vendor" / "girepository-1.0"
if _TYPELIB_DIR.is_dir():
    _old_typelib_path = os.environ.get("GI_TYPELIB_PATH")
    os.environ["GI_TYPELIB_PATH"] = str(_TYPELIB_DIR) + (
        os.pathsep + _old_typelib_path if _old_typelib_path else ""
    )

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("WebKit", "6.0")
from gi.repository import Gdk, GLib, Gtk, WebKit  # noqa: E402

from . import markdown_render  # noqa: E402
from .webview_lifecycle import dispose_webview  # noqa: E402
from . import diagnostics

CSS = """
.tag-note-frame { border: 1px solid alpha(currentColor, 0.18); border-radius: 7px; }
.tag-note-source { font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace; }
.tag-note-preview { background: transparent; border-top: 1px solid alpha(currentColor, 0.12); }
.tag-note-hint { font-size: 0.82em; opacity: 0.65; }
"""


class TagNoteEditor(Gtk.Box):
    """Auto-growing Markdown editor followed by its rendered preview."""

    def __init__(
        self,
        text: str,
        submit: Callable[[], None],
        file_refs: Callable[[str], dict[int, tuple[str, str, int]]] | None = None,
        open_file: Callable[[int], None] | None = None,
        font_size: int | None = None,
        theme_mode: Callable[[], str] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.submit = submit
        self.file_refs = file_refs
        self.open_file = open_file
        self._font_size = font_size
        self._theme_mode = theme_mode
        self._timer: int | None = None
        self._height_timer: int | None = None
        self._webview_cleaned = False
        self._loading = True
        self._install_css()

        self._last_saved = (text or "").strip()
        self._expanded = False

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.append(Gtk.Label(label="备注原文", xalign=0))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        header.append(spacer)
        self.expand_button = Gtk.Button(label="展开")
        self.expand_button.add_css_class("flat")
        self.expand_button.set_tooltip_text("展开备注原文")
        self.expand_button.connect("clicked", lambda _b: self._toggle_expanded())
        header.append(self.expand_button)
        self.append(header)

        self.buffer = Gtk.TextBuffer()
        self.buffer.set_text(text or "")
        self.view = Gtk.TextView(buffer=self.buffer)
        self.view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.view.set_top_margin(6)
        self.view.set_bottom_margin(6)
        self.view.set_left_margin(8)
        self.view.set_right_margin(8)
        self.view.add_css_class("tag-note-source")
        self.scroller = Gtk.ScrolledWindow()
        self.scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroller.set_has_frame(False)
        self.scroller.set_child(self.view)
        self.scroller.set_min_content_height(76)
        self.scroller.add_css_class("tag-note-frame")
        self.append(self.scroller)

        self.preview = WebKit.WebView()
        self._content_manager = self.preview.get_user_content_manager()
        if self.open_file is not None:
            self._content_manager.register_script_message_handler("openFile")
            self._content_manager.connect(
                "script-message-received::openFile", self._on_open_file
            )
        self._content_manager.register_script_message_handler("noteHeight")
        self._content_manager.connect(
            "script-message-received::noteHeight", self._on_note_height
        )
        self.preview.set_hexpand(True)
        self.preview.set_vexpand(False)
        self.preview.set_size_request(-1, 120)
        self.preview.set_can_focus(False)
        self.preview.add_css_class("tag-note-preview")
        self.preview.connect("load-changed", self._on_preview_loaded)
        self.preview.connect("notify::width", lambda *_a: self._schedule_measure())
        self.append(self.preview)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        hint = Gtk.Label(label="Markdown 备注 · 下方为预览", xalign=0)
        hint.add_css_class("tag-note-hint")
        hint.set_hexpand(True)
        footer.append(hint)
        save = Gtk.Button(label="保存备注")
        save.add_css_class("flat")
        save.set_tooltip_text("Ctrl+S")
        save.connect("clicked", lambda _b: self._commit())
        footer.append(save)
        self.append(footer)

        self.buffer.connect("changed", self._on_changed)
        controller = Gtk.EventControllerKey()
        controller.connect("key-pressed", self._on_key)
        self.view.add_controller(controller)
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", lambda *_a: self._flush())
        self.view.add_controller(focus)
        self._loading = False
        self._resize()
        self._render_preview()

    def _on_open_file(self, _manager, value) -> None:
        if self.open_file is None:
            return
        try:
            self.open_file(int(value.to_string()))
        except (TypeError, ValueError):
            return

    def _install_css(self) -> None:
        provider = Gtk.CssProvider()
        provider.load_from_string(CSS)
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def get_text(self) -> str:
        return self.buffer.get_text(
            self.buffer.get_start_iter(), self.buffer.get_end_iter(), True
        ).strip()

    def _on_key(self, _controller, keyval, _code, state) -> bool:
        if (state & Gdk.ModifierType.CONTROL_MASK) and keyval in (Gdk.KEY_s, Gdk.KEY_S):
            self._commit()
            return True
        if (state & Gdk.ModifierType.CONTROL_MASK) and keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self._commit()
            return True
        return False

    def _on_changed(self, *_args) -> None:
        if self._loading:
            return
        self._resize()
        if self._timer is not None:
            GLib.source_remove(self._timer)
        self._timer = GLib.timeout_add(220, self._render_preview)

    def _resize(self) -> None:
        text = self.get_text()
        # Collapsed intentionally shows a single line.  Expanded grows with
        # the note, but stays capped so a huge note does not push the preview
        # out of reach.
        if not self._expanded:
            # Shrink the minimum first, then the maximum: GTK asserts if the
            # new maximum is smaller than the current minimum.
            self.scroller.set_min_content_height(30)
            self.scroller.set_max_content_height(30)
            return
        lines = text.count("\n") + 1 + len(text) // 72
        rows = max(3, min(20, lines))
        # Grow the maximum first, then raise the minimum.
        self.scroller.set_max_content_height(520)
        self.scroller.set_min_content_height(max(180, rows * 22))

    def _toggle_expanded(self) -> None:
        self._expanded = not self._expanded
        self.expand_button.set_label("收起" if self._expanded else "展开")
        self.expand_button.set_tooltip_text("收起备注原文" if self._expanded else "展开备注原文")
        self._resize()

    def _render_preview(self) -> bool:
        self._timer = None
        if self._webview_cleaned:
            return False
        text = self.get_text()
        refs = self.file_refs(text) if self.file_refs is not None else None
        html = markdown_render.render_document(
            text,
            file_refs=refs,
            font_size=self._font_size,
            theme_mode=self._theme_mode() if self._theme_mode is not None else None,
        )
        # `content-visibility: auto` keeps large documents cheap, but makes
        # scrollHeight unreliable while off-screen blocks are skipped.  The
        # note preview is sized from its content, so render every block.
        html = html.replace(
            "</head>",
            "<style>article > * { content-visibility: visible !important; }"
            "html, body { overflow: hidden; }</style></head>",
            1,
        )
        self.preview.load_html(html, None)
        return False

    def cleanup_webviews(self) -> None:
        """Stop preview timers and release the WebView when this page leaves."""
        self._webview_cleaned = True
        for name in ("_timer", "_height_timer"):
            timer = getattr(self, name)
            if timer is not None:
                GLib.source_remove(timer)
                setattr(self, name, None)
        dispose_webview(self.preview)

    def apply_preview_theme(self) -> None:
        if not self._webview_cleaned:
            self._render_preview()

    def apply_preview_font_size(self, font_size: int | None = None) -> None:
        if self._webview_cleaned:
            return
        if font_size is not None:
            self._font_size = int(font_size)
        px = markdown_render.preview_font_px(self._font_size)
        script = f"window.__categorySetFontSize && window.__categorySetFontSize({px:g});"
        try:
            self.preview.evaluate_javascript(
                script, -1, None, None, None, None, None
            )
        except Exception as exc:
            diagnostics.report_exception(
                "TagNoteEditor.apply_preview_font_size", exc, level="debug"
            )

    def _on_preview_loaded(self, _view, event) -> None:
        if self._webview_cleaned:
            return
        if event == WebKit.LoadEvent.FINISHED:
            # Images and fonts can settle after FINISHED.  Re-measure a couple
            # of times instead of keeping the initial 120px placeholder.
            self._schedule_measure()
            GLib.timeout_add(300, self._schedule_measure)
            GLib.timeout_add(800, self._schedule_measure)

    def _schedule_measure(self) -> bool:
        if self._webview_cleaned:
            return False
        if self._height_timer is not None:
            GLib.source_remove(self._height_timer)
        self._height_timer = GLib.timeout_add(60, self._measure_preview)
        return False

    def _measure_preview(self) -> bool:
        self._height_timer = None
        if self._webview_cleaned:
            return False
        script = (
            "(() => {"
            "const h = Math.max("
            "document.body ? document.body.scrollHeight : 0,"
            "document.documentElement ? document.documentElement.scrollHeight : 0"
            ");"
            "window.webkit.messageHandlers.noteHeight.postMessage(h);"
            "})();"
        )
        try:
            self.preview.evaluate_javascript(script, -1, None, None, None, None, None)
        except Exception as exc:
            diagnostics.report_exception("TagNoteEditor._measure_preview", exc, level="debug")
        return False

    def _on_note_height(self, _manager, value) -> None:
        try:
            height = int(round(value.to_double()))
        except (AttributeError, TypeError, ValueError):
            return
        self._set_preview_height(height)

    def _set_preview_height(self, height: int) -> None:
        # Never let a pathological document create an unbounded GTK widget.
        height = max(120, min(20000, int(height)))
        if self.preview.get_size_request().height == height:
            return
        self.preview.set_size_request(-1, height)

    def _commit(self) -> None:
        text = self.get_text()
        if text == self._last_saved:
            self._render_preview()
            return
        self.submit()
        self._last_saved = text

    def _flush(self) -> None:
        if self._timer is not None:
            GLib.source_remove(self._timer)
            self._timer = None
        self._render_preview()
        if self.get_text() != self._last_saved:
            self._commit()
