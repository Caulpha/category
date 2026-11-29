"""Category plugin: a small per-inspired todo page."""

from __future__ import annotations


def activate(context) -> None:
    """Register the Simple Todo page."""

    def build_page(page_context):
        from .ui import build_page as build

        return build(page_context)

    context.register_page(
        "board",
        "Simple Todo",
        build_page,
        on_close=None,
    )


__all__ = ["activate"]
