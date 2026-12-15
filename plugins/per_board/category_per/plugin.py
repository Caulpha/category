"""Category plugin entry point for the native per planner."""

from __future__ import annotations


def activate(context) -> None:
    """Register per's native GTK4 page."""

    def build_page(page_context):
        from .ui import PerPage

        return PerPage(page_context)

    context.register_page("board", "per", build_page, on_close=None)


def deactivate() -> None:
    """Nothing global to stop: the page is ordinary GTK state."""


__all__ = ["activate", "deactivate"]
