"""Category plugin entry point for Diem."""

from __future__ import annotations


def activate(context) -> None:
    """Register Diem's diary and settings pages."""

    def build_page(page_context):
        from .ui import DiaryPage

        return DiaryPage(page_context)

    def build_settings(page_context):
        from .settings import build_settings as make_settings

        return make_settings(page_context)

    context.register_page("diary", "Diem", build_page, on_close=None)
    context.register_page("settings", "Diem 设置", build_settings)


def deactivate() -> None:
    """Nothing global to stop beyond the managed page widgets."""


__all__ = ["activate", "deactivate"]
