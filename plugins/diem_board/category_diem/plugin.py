"""Category plugin entry point for Diem."""

from __future__ import annotations


def activate(context) -> None:
    """Register Diem's diary page."""

    def build_page(page_context):
        from .ui import DiaryPage

        return DiaryPage(page_context)

    context.register_page("diary", "Diem", build_page, on_close=None)


def deactivate() -> None:
    """Nothing global to stop beyond the managed page widgets."""


__all__ = ["activate", "deactivate"]
