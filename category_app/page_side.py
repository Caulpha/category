"""Right-hand side panels attached to a content page.

A page can return a plain callable (legacy) or a :class:`PageSide`.  The
latter has a stable key and is cached by the window, so refreshing the tab
strip does not tear down and rebuild the same detail panel.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402


@dataclass(frozen=True)
class PageSide:
    """A lazily built widget for the right-hand detail pane.

    ``update`` is optional; when present it refreshes the existing widget
    from current database state instead of rebuilding the whole pane.
    """

    key: str
    build: Callable[[], Gtk.Widget]
    update: Callable[[Gtk.Widget], None] | None = None
