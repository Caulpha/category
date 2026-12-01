"""Row reuse and reconciliation for the sidebar tree.

A render is a transaction: :meth:`SidebarRowReconciler.begin` snapshots the
rows currently attached to the list, the builders append the rows they want,
and :meth:`SidebarRowReconciler.reconcile` applies the result.  Rows that are
still present with the same identity and visual fingerprint are left attached,
so their signals, gestures, menus and labels stay alive across refreshes.
"""

from __future__ import annotations

from typing import Any

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402


def entry_row_key(entry: dict[str, Any]) -> str:
    """Return the stable identity used to match a tree entry across renders."""
    kind = str(entry.get("kind") or "")
    if not kind:
        kind = "dir" if entry.get("is_dir") else "file"
    identity = entry.get("path_key") or entry.get("path") or entry.get("name") or ""
    return f"{kind}:{identity}"


class SidebarRowReconciler:
    """Collect and reconcile one sidebar render without rebuilding clean rows.

    The reconciler is deliberately per-render rather than long-lived: a
    ``begin()`` call captures the old rows, and ``reconcile()`` consumes the
    new sequence and ends the transaction.  Nothing is attached to the list
    during the build, which also means an exception cannot leave a half-built
    tree spliced into the visible rows.
    """

    def __init__(self, listbox: Any):
        self.listbox = listbox
        self._pool: dict[str, list[Any]] = {}
        self._rows: list[Any] = []
        self._active = False

    def begin(self) -> None:
        if self._active:
            raise RuntimeError("sidebar row render already active")
        self._active = True
        self._pool = {}
        for row in self.list_rows():
            key = getattr(row, "_sidebar_key", None)
            if key is not None:
                self._pool.setdefault(key, []).append(row)
        self._rows = []

    def take(self, key: str, fingerprint: Any) -> Any | None:
        """Take a reusable row with the same key and visual fingerprint."""
        if not self._active:
            raise RuntimeError("sidebar row render is not active")
        candidates = self._pool.get(key)
        if not candidates:
            return None
        for index, candidate in enumerate(candidates):
            if getattr(candidate, "_sidebar_fp", None) == fingerprint:
                candidates.pop(index)
                return candidate
        return None

    def append(self, row: Any) -> None:
        """Queue a row for the current render; it is attached by reconcile()."""
        if not self._active:
            raise RuntimeError("sidebar row render is not active")
        self._rows.append(row)

    def list_rows(self) -> list[Any]:
        rows: list[Any] = []
        child = self.listbox.get_first_child()
        while child is not None:
            rows.append(child)
            child = child.get_next_sibling()
        return rows

    def reconcile(self) -> None:
        """Apply the collected sequence, touching only rows that moved."""
        if not self._active:
            raise RuntimeError("sidebar row render is not active")
        new_rows = self._rows
        current = self.list_rows()
        if len(current) == len(new_rows) and all(
            left is right for left, right in zip(current, new_rows)
        ):
            self._active = False
            return
        scroller = self.listbox.get_ancestor(Gtk.ScrolledWindow)
        adjustment = scroller.get_vadjustment() if scroller is not None else None
        value = adjustment.get_value() if adjustment is not None else 0.0
        new_ids = {id(row) for row in new_rows}
        for row in current:
            if id(row) not in new_ids:
                self.listbox.remove(row)
        for index, row in enumerate(new_rows):
            if self.listbox.get_row_at_index(index) is row:
                continue
            if row.get_parent() is self.listbox:
                self.listbox.remove(row)
            self.listbox.insert(row, index)
        if adjustment is not None:
            adjustment.set_value(value)
        self._active = False
