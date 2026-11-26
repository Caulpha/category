"""Searchable command palette for :class:`category_app.app.Window`."""

from __future__ import annotations

from typing import Iterable, Mapping

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from .commands import Command  # noqa: E402


def _shortcut_label(raw: str | None) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return ""
    valid, key, mods = Gtk.accelerator_parse(raw.strip())
    if not valid or not key:
        return raw
    return Gtk.accelerator_get_label(key, Gdk.ModifierType(mods))


class CommandPalette(Gtk.Window):
    """A small modal window with a filter and a runnable command list."""

    def __init__(
        self,
        parent: Gtk.Window,
        commands: Iterable[Command],
        shortcuts: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(transient_for=parent, modal=True, title="命令")
        self.set_default_size(560, 420)
        self.set_resizable(True)
        self.set_hide_on_close(False)
        self._commands = list(commands)
        self._shortcuts = dict(shortcuts or {})
        self._rows: list[Gtk.ListBoxRow] = []

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(10)
        box.set_margin_bottom(10)
        box.set_margin_start(10)
        box.set_margin_end(10)
        self.entry = Gtk.SearchEntry()
        self.entry.set_placeholder_text("输入命令名称…")
        self.entry.connect("search-changed", lambda _e: self._refresh())
        self.entry.connect("activate", lambda _e: self._run_first())
        box.append(self.entry)
        self.list = Gtk.ListBox()
        self.list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.list.set_activate_on_single_click(False)
        self.list.connect("row-activated", lambda _l, row: self._run_row(row))
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        scroller.set_child(self.list)
        box.append(scroller)
        footer = Gtk.Label(
            label="Enter 执行 · Esc 关闭 · 点击命令也可执行",
            xalign=0,
        )
        footer.add_css_class("dim-label")
        box.append(footer)
        self.set_child(box)

        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)
        self._refresh()

    def present(self) -> None:
        super().present()
        self.entry.grab_focus()

    def _filtered(self) -> list[Command]:
        query = self.entry.get_text().strip().casefold()
        if not query:
            return [command for command in self._commands if command.is_enabled()]
        matches: list[Command] = []
        for command in self._commands:
            haystack = f"{command.title} {command.detail} {command.ident}".casefold()
            if query in haystack and command.is_enabled():
                matches.append(command)
        return matches

    def _refresh(self) -> None:
        child = self.list.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.list.remove(child)
            child = nxt
        self._rows.clear()
        for command in self._filtered():
            row = Gtk.ListBoxRow()
            row.command = command  # type: ignore[attr-defined]
            content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            content.set_margin_top(6)
            content.set_margin_bottom(6)
            content.set_margin_start(6)
            content.set_margin_end(6)
            title = Gtk.Label(label=command.title, xalign=0)
            title.set_hexpand(True)
            content.append(title)
            shortcut = _shortcut_label(self._shortcut_for(command))
            if shortcut:
                hint = Gtk.Label(label=shortcut)
                hint.add_css_class("dim-label")
                content.append(hint)
            row.set_child(content)
            self.list.append(row)
            self._rows.append(row)
        if self._rows:
            self.list.select_row(self._rows[0])

    def _shortcut_for(self, command: Command) -> str | None:
        if command.shortcut_key is None:
            return None
        return self._shortcuts.get(command.shortcut_key)

    def _run_first(self) -> None:
        row = self.list.get_selected_row() or (self._rows[0] if self._rows else None)
        if row is not None:
            self._run_row(row)

    def _run_row(self, row: Gtk.ListBoxRow) -> None:
        command = getattr(row, "command", None)
        if not isinstance(command, Command) or not command.is_enabled():
            return
        command.run()
        self.close()

    def _on_key(self, _controller, keyval: int, _keycode: int, state: int) -> bool:
        if keyval == Gdk.KEY_Escape:
            self.close()
            return True
        return False
