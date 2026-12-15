"""GTK controller for quick-input snippets and auto-pairing.

One instance is attached to each editable GtkSource.View.  It must be called
from the owner's CAPTURE key handler before the Vim layer so that a visible
candidate can consume the confirm key (Tab by default) instead of inserting a
literal tab.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

from .editor_input import (  # noqa: E402
    AUTO_PAIR_CLOSERS,
    AUTO_PAIR_ENABLED_DEFAULT,
    AUTO_PAIR_OPENERS,
    QUICK_INPUT_ENABLED_DEFAULT,
    auto_pair_backspace,
    auto_pair_insert,
    normalize_quick_input_items,
    normalize_quick_input_key,
    snippet_candidates,
)

_MAX_CONTEXT_CHARS = 120


class EditorAssist:
    """Small, non-modal candidate popover plus automatic pairing."""

    def __init__(
        self,
        view: Gtk.TextView,
        buffer: Gtk.TextBuffer,
        config_getter: Callable[[], Any],
        *,
        typing_allowed: Callable[[], bool] | None = None,
    ) -> None:
        self.view = view
        self.buffer = buffer
        self._config_getter = config_getter
        self._typing_allowed = typing_allowed or self._default_typing_allowed
        self._enabled = QUICK_INPUT_ENABLED_DEFAULT
        self._key = "Tab"
        self._items: list[dict[str, str]] = []
        self._auto_pair = AUTO_PAIR_ENABLED_DEFAULT
        self._token = ""
        self._candidates: list[dict[str, str]] = []
        self._selected = 0
        self._rows: list[tuple[Gtk.Button, Gtk.Label]] = []
        self._refresh_id: int = 0
        self._closing = False

        self._hint = Gtk.Label(xalign=0)
        self._hint.add_css_class("dim-label")
        self._hint.set_margin_start(4)
        self._hint.set_margin_end(4)
        self._candidate_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._candidate_box.set_margin_start(4)
        self._candidate_box.set_margin_end(4)
        self._candidate_box.set_margin_top(4)
        self._candidate_box.set_margin_bottom(4)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        content.append(self._candidate_box)
        content.append(self._hint)
        content.set_size_request(220, -1)
        self._popover = Gtk.Popover()
        self._popover.set_child(content)
        self._popover.set_has_arrow(True)
        self._popover.set_autohide(False)
        self._popover.set_can_focus(False)
        self._popover.set_focusable(False)
        self._popover.set_parent(view)

        buffer.connect("changed", self._on_buffer_changed)
        buffer.connect("notify::cursor-position", self._on_cursor_changed)
        view.connect("destroy", self._on_view_destroy)
        self.apply_settings()

    # -- settings ----------------------------------------------------
    def apply_settings(self) -> None:
        """Re-read editor settings and refresh any visible candidates."""
        editor: dict[str, Any] = {}
        try:
            config = self._config_getter()
            data = getattr(config, "data", None)
            if isinstance(data, dict):
                raw = data.get("editor")
                if isinstance(raw, dict):
                    editor = raw
        except Exception:
            editor = {}
        self._enabled = bool(
            editor.get("quick_input_enabled", QUICK_INPUT_ENABLED_DEFAULT)
        )
        self._key = normalize_quick_input_key(
            editor.get("quick_input_key", "Tab")
        )
        self._items = normalize_quick_input_items(
            editor.get("quick_input_items", [])
        )
        self._auto_pair = bool(
            editor.get("auto_pair_enabled", AUTO_PAIR_ENABLED_DEFAULT)
        )
        self._schedule_refresh()

    def _default_typing_allowed(self) -> bool:
        try:
            return bool(self.view.get_editable()) and self.view.is_sensitive()
        except Exception:
            return True

    def _typing_ok(self) -> bool:
        try:
            if not self.view.get_editable() or not self.view.is_sensitive():
                return False
            return bool(self._typing_allowed())
        except Exception:
            return False

    # -- GTK compatibility helpers ----------------------------------
    def _selection(self) -> tuple[Any, Any] | None:
        """Return selection bounds across GTK bindings that return 0 or 2 values."""
        try:
            raw = self.buffer.get_selection_bounds()
        except Exception:
            return None
        if not raw:
            return None
        if len(raw) == 2:
            start, end = raw
        elif len(raw) == 3:
            has_selection, start, end = raw
            if not has_selection:
                return None
        else:
            return None
        return start, end

    def _text(self) -> str:
        return self.buffer.get_text(
            self.buffer.get_start_iter(), self.buffer.get_end_iter(), False
        )

    # -- candidate refresh ------------------------------------------
    def _on_buffer_changed(self, *_args) -> None:
        self._schedule_refresh()

    def _on_cursor_changed(self, *_args) -> None:
        self._schedule_refresh()

    def _on_view_destroy(self, *_args) -> None:
        self._closing = True
        if self._refresh_id:
            GLib.source_remove(self._refresh_id)
            self._refresh_id = 0
        try:
            self._popover.popdown()
            self._popover.unparent()
        except (AttributeError, RuntimeError):
            pass

    def _schedule_refresh(self) -> None:
        if self._closing:
            return
        if self._refresh_id:
            return
        self._refresh_id = GLib.idle_add(self._refresh_from_idle)

    def _refresh_from_idle(self) -> bool:
        self._refresh_id = 0
        self._refresh_now()
        return False

    def _context(self) -> tuple[str, list[dict[str, str]]]:
        if not self._enabled or not self._typing_ok():
            return "", []
        if self._selection() is not None:
            return "", []
        cursor = self.buffer.get_iter_at_mark(self.buffer.get_insert())
        cursor_offset = int(cursor.get_offset())
        start_offset = max(0, cursor_offset - _MAX_CONTEXT_CHARS)
        start = self.buffer.get_iter_at_offset(start_offset)
        text = self.buffer.get_text(start, cursor, False)
        token, matches = snippet_candidates(text, self._items)
        return token, matches

    def _confirm_key(self) -> tuple[int, int]:
        valid, key, mods = Gtk.accelerator_parse(self._key)
        if not valid:
            valid, key, mods = Gtk.accelerator_parse("Tab")
        if not valid:
            return 0, 0
        mask = Gtk.accelerator_get_default_mod_mask()
        return int(key), int(mods) & int(mask)

    def _hint_text(self) -> str:
        return f"{self._key} 确认  ·  ↑↓ 选择"

    def _rebuild_rows(self) -> None:
        for child in list(self._candidate_box):
            self._candidate_box.remove(child)
        self._rows.clear()
        for index, item in enumerate(self._candidates):
            button = Gtk.Button()
            button.add_css_class("flat")
            button.set_halign(Gtk.Align.FILL)
            button.set_hexpand(True)
            button.set_can_focus(False)
            button.set_focusable(False)
            label = Gtk.Label(xalign=0)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            label.set_max_width_chars(46)
            label.set_text(
                f"{item['from']}  →  {item['to'].replace(chr(10), ' ↵ ')}"
            )
            button.set_child(label)
            button.connect(
                "clicked",
                lambda _button, idx=index: self._accept_index(idx),
            )
            self._candidate_box.append(button)
            self._rows.append((button, label))
        self._update_highlight()

    def _update_highlight(self) -> None:
        for index, (_button, label) in enumerate(self._rows):
            item = self._candidates[index]
            prefix = "▶ " if index == self._selected else "   "
            label.set_text(
                f"{prefix}{item['from']}  →  {item['to'].replace(chr(10), ' ↵ ')}"
            )

    def _refresh_now(self) -> None:
        token, matches = self._context()
        if (token, matches) != (self._token, self._candidates):
            self._selected = 0
        self._token = token
        self._candidates = matches
        if not matches:
            self._hide()
            return
        self._selected = max(0, min(self._selected, len(matches) - 1))
        self._rebuild_rows()
        self._hint.set_text(self._hint_text())
        try:
            if not self.view.get_mapped():
                return
            cursor = self.buffer.get_iter_at_mark(self.buffer.get_insert())
            rect = self.view.get_iter_location(cursor)
            x, y = self.view.buffer_to_window_coords(
                Gtk.TextWindowType.WIDGET, rect.x, rect.y + rect.height
            )
            point = Gdk.Rectangle()
            point.x = max(0, x)
            point.y = max(0, y)
            point.width = 1
            point.height = 1
            self._popover.set_pointing_to(point)
            if not self._popover.get_visible():
                self._popover.popup()
        except Exception:
            self._hide()

    def _hide(self) -> None:
        try:
            if self._popover.get_visible():
                self._popover.popdown()
        except (AttributeError, RuntimeError):
            pass

    # -- actions -----------------------------------------------------
    def _move_selection(self, delta: int) -> None:
        if not self._candidates:
            return
        self._selected = (self._selected + delta) % len(self._candidates)
        self._update_highlight()

    def _accept_index(self, index: int) -> None:
        if not self._candidates:
            return
        index = max(0, min(index, len(self._candidates) - 1))
        token, matches = self._context()
        if not matches or token != self._token:
            self._refresh_now()
            return
        item = matches[index]
        cursor = self._cursor_offset()
        self._replace(
            cursor - len(token),
            cursor,
            item["to"],
            cursor - len(token) + len(item["to"]),
        )
        self._hide()
        self.view.grab_focus()

    def _cursor_offset(self) -> int:
        cursor = self.buffer.get_iter_at_mark(self.buffer.get_insert())
        return int(cursor.get_offset())

    def _replace(
        self, start_offset: int, end_offset: int, text: str, new_cursor: int
    ) -> None:
        start_offset = max(0, min(start_offset, end_offset))
        start = self.buffer.get_iter_at_offset(start_offset)
        end = self.buffer.get_iter_at_offset(max(start_offset, end_offset))
        self.buffer.begin_user_action()
        try:
            self.buffer.delete(start, end)
            insert_at = self.buffer.get_iter_at_offset(start_offset)
            self.buffer.insert(insert_at, text)
            self.buffer.place_cursor(self.buffer.get_iter_at_offset(new_cursor))
        finally:
            self.buffer.end_user_action()
        self.view.scroll_to_mark(self.buffer.get_insert(), 0.0, True, 0.0, 0.0)

    def _next_char(self) -> str:
        start = self.buffer.get_iter_at_mark(self.buffer.get_insert())
        end = start.copy()
        # Gtk.TextIter.forward_char() returns False at the final character
        # even though it moved onto the end iterator, so compare offsets by
        # reading the range instead of trusting its boolean result.
        end.forward_char()
        return self.buffer.get_text(start, end, False)

    def _prev_char(self) -> str:
        end = self.buffer.get_iter_at_mark(self.buffer.get_insert())
        start = end.copy()
        start.backward_char()
        return self.buffer.get_text(start, end, False)

    def _wrap_selection(self, char: str, close: str) -> bool:
        selection = self._selection()
        if selection is None:
            return False
        start, end = selection
        text = self.buffer.get_text(start, end, False)
        start_offset = start.get_offset()
        end_offset = end.get_offset()
        self._replace(
            start_offset,
            end_offset,
            char + text + close,
            end_offset + 2,
        )
        return True

    def handle_key(self, keyval: int, state: int) -> bool:
        """Handle quick-input confirm/navigation and auto-pairing.

        Returns ``True`` when this key must not be processed by GTK's default
        insertion or by the Vim layer.
        """
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        alt = bool(state & Gdk.ModifierType.ALT_MASK)
        meta = bool(state & Gdk.ModifierType.META_MASK)
        name = Gdk.keyval_name(keyval) or ""

        token, matches = self._context()
        if token and matches:
            self._token = token
            self._candidates = matches
            expect_key, expect_mods = self._confirm_key()
            mask = Gtk.accelerator_get_default_mod_mask()
            if keyval == expect_key and (state & mask) == expect_mods:
                self._selected = max(0, min(self._selected, len(matches) - 1))
                self._accept_index(self._selected)
                return True
            if self._popover.get_visible() and not ctrl and not alt and not meta:
                if name == "Up":
                    self._move_selection(-1)
                    return True
                if name == "Down":
                    self._move_selection(1)
                    return True
                if name == "Escape":
                    self._hide()
                    return True

        if not self._typing_ok():
            return False
        if ctrl or alt or meta:
            return False

        text = self._text()
        cursor = self._cursor_offset()

        if name == "BackSpace" and self._auto_pair:
            deletion = auto_pair_backspace(text, cursor)
            if deletion is not None:
                self._replace(deletion, cursor + 1, "", deletion)
                return True

        code = Gdk.keyval_to_unicode(keyval)
        if not code:
            return False
        char = chr(code)

        if self._auto_pair and char in AUTO_PAIR_OPENERS:
            selection = self._selection()
            if selection is not None:
                return self._wrap_selection(char, AUTO_PAIR_OPENERS[char])

        if self._auto_pair and char in AUTO_PAIR_CLOSERS and self._next_char() == char:
            self.buffer.place_cursor(
                self.buffer.get_iter_at_offset(cursor + 1)
            )
            return True

        if self._auto_pair and char in AUTO_PAIR_OPENERS:
            plan = auto_pair_insert(text, cursor, char)
            if plan is None:
                return False
            new_text, new_cursor = plan
            if new_text == text:
                self.buffer.place_cursor(
                    self.buffer.get_iter_at_offset(new_cursor)
                )
                return True
            self._replace(
                cursor,
                cursor,
                new_text[cursor : new_cursor + 1],
                new_cursor,
            )
            return True
        return False
