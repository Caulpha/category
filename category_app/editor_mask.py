"""Solid-colour mask overlay for the source editors.

The overlay sits *outside* the :class:`Gtk.ScrolledWindow` on purpose: making
the overlay the scroller's child would hide ``GtkScrollable`` and break
scrolling.  A transparent widget is layered above the scroller and paints only
the parts of the viewport outside the cursor window.

Painting uses :class:`Gtk.Snapshot` rather than a Cairo draw callback: PyGObject
in the bundled environment cannot convert ``cairo.Context``, while snapshots
need only ``Gdk.RGBA`` and ``Graphene.Rect``.
"""

from __future__ import annotations

import os
from pathlib import Path

_TYPELIB_DIR = Path(__file__).resolve().parent / "vendor" / "girepository-1.0"
if _TYPELIB_DIR.is_dir():
    _old_typelib_path = os.environ.get("GI_TYPELIB_PATH")
    os.environ["GI_TYPELIB_PATH"] = str(_TYPELIB_DIR) + (
        os.pathsep + _old_typelib_path if _old_typelib_path else ""
    )

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("GtkSource", "5")
from gi.repository import Gdk, Graphene, Gtk, GtkSource  # noqa: E402

from .mask import (  # noqa: E402
    MASK_COLOR_DEFAULT,
    mask_outside_ranges,
    normalize_mask_mode,
    normalize_mask_window,
)


class _MaskCanvas(Gtk.Widget):
    """A non-interactive surface that forwards snapshots to its overlay."""

    def __init__(self, owner: "MaskOverlay") -> None:
        super().__init__()
        self._owner = owner
        self.set_can_target(False)
        self.set_hexpand(True)
        self.set_vexpand(True)

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        self._owner._paint(
            snapshot,
            self.get_width(),
            self.get_height(),
        )


class MaskOverlay(Gtk.Overlay):
    """Paint an opaque mask over lines outside the cursor window."""

    def __init__(
        self,
        scroller: Gtk.ScrolledWindow,
        view: GtkSource.View,
        *,
        color: str = MASK_COLOR_DEFAULT,
        mode: str = "center",
        window: int = 6,
        enabled: bool = False,
    ) -> None:
        super().__init__()
        self.scroller = scroller
        self.view = view
        self._mode = normalize_mask_mode(mode)
        self._window = normalize_mask_window(window)
        self._color = Gdk.RGBA()
        self._set_color_value(color)
        self._enabled = bool(enabled)

        self.set_child(scroller)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_overflow(Gtk.Overflow.HIDDEN)

        self.canvas = _MaskCanvas(self)
        self.add_overlay(self.canvas)
        self.set_measure_overlay(self.canvas, False)
        self.canvas.set_visible(self._enabled)

        buffer = self.view.get_buffer()
        if buffer is not None:
            buffer.connect("changed", self._queue_draw)
            buffer.connect("notify::cursor-position", self._queue_draw)
        self.view.connect("map", self._queue_draw)
        for adjustment in (
            scroller.get_vadjustment(),
            scroller.get_hadjustment(),
        ):
            if adjustment is not None:
                adjustment.connect("value-changed", self._queue_draw)
        scrollbar = scroller.get_vscrollbar()
        if scrollbar is not None:
            scrollbar.connect("notify::visible", self._queue_draw)
        self.connect("map", self._queue_draw)

    # -- state -------------------------------------------------------
    def set_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._enabled:
            return
        self._enabled = enabled
        self.canvas.set_visible(enabled)
        if enabled:
            self.canvas.queue_draw()

    def is_enabled(self) -> bool:
        return self._enabled

    def set_settings(self, *, color: str, mode: str, window: int) -> None:
        self._set_color_value(color)
        self._mode = normalize_mask_mode(mode)
        self._window = normalize_mask_window(window)
        self._queue_draw()

    def _set_color_value(self, color: str) -> None:
        rgba = Gdk.RGBA()
        if not rgba.parse(str(color or "")):
            rgba.parse(MASK_COLOR_DEFAULT)
        self._color = rgba

    # -- drawing -----------------------------------------------------
    def _queue_draw(self, *_args) -> None:
        if self._enabled:
            self.canvas.queue_draw()

    def _line_top(self, line: int) -> int | None:
        buffer = self.view.get_buffer()
        if buffer is None:
            return None
        ok, iterator = buffer.get_iter_at_line(line)
        if not ok:
            return None
        yr = self.view.get_line_yrange(iterator)
        if yr is None:
            return None
        # GTK4/PyGObject returns (y, height); older bindings returned
        # (ok, y, height).  Accept both so a distro upgrade cannot silently
        # paint every block at y=0.
        if hasattr(yr, "y"):
            y = yr.y
        elif len(yr) == 3:
            y = yr[1]
        else:
            y = yr[0]
        coords = self.view.buffer_to_window_coords(
            Gtk.TextWindowType.WIDGET, 0, y
        )
        if coords is None:
            return None
        if hasattr(coords, "window_y"):
            return int(coords.window_y)
        return int(coords[-1])

    def _paint(self, snapshot: Gtk.Snapshot, width: int, height: int) -> None:
        if not self._enabled or width <= 0 or height <= 0:
            return
        buffer = self.view.get_buffer()
        if buffer is None:
            return
        line_count = buffer.get_line_count()
        if line_count <= 0:
            return
        insert = buffer.get_iter_at_mark(buffer.get_insert())
        cursor_line = insert.get_line()
        ranges = mask_outside_ranges(
            cursor_line, line_count, self._mode, self._window
        )
        if not ranges:
            return

        scrollbar = self.scroller.get_vscrollbar()
        scrollbar_width = 0
        if scrollbar is not None and scrollbar.get_visible():
            scrollbar_width = scrollbar.get_width()
        view_width = min(
            width,
            self.view.get_width(),
            max(0, self.scroller.get_width() - scrollbar_width),
        )
        view_height = min(height, self.view.get_height())
        gutter = self.view.get_gutter(Gtk.TextWindowType.LEFT)
        x0 = min(view_width, gutter.get_width() if gutter is not None else 0)
        if view_width <= x0:
            return

        for first, last in ranges:
            top = 0 if first == 0 else self._line_top(first)
            bottom = (
                view_height
                if last == line_count - 1
                else self._line_top(last + 1)
            )
            if top is None or bottom is None or bottom <= top:
                continue
            if bottom <= 0 or top >= view_height:
                continue
            top = max(0, top)
            bottom = min(view_height, bottom)
            if bottom <= top:
                continue
            rect = Graphene.Rect().init(x0, top, view_width - x0, bottom - top)
            snapshot.append_color(self._color, rect)
